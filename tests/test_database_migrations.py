import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

import database.db_manager as db_manager
from database.db_manager import DatabaseManager

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "database" / "schema.sql"


class TestDatabaseMigrations(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.raiz = Path(self.tmp.name)
        self.migrations_originais = db_manager.MIGRATIONS_DIR
        self.migrations_teste = self.raiz / "migrations"
        shutil.copytree(self.migrations_originais, self.migrations_teste)
        db_manager.MIGRATIONS_DIR = self.migrations_teste
        self.db_path = str(self.raiz / "mercado.db")

    def tearDown(self):
        db_manager.MIGRATIONS_DIR = self.migrations_originais
        self.tmp.cleanup()

    def test_migracao_aplicada_e_checksum_nao_pode_ser_alterado(self):
        DatabaseManager(self.db_path, str(SCHEMA))
        migration = self.migrations_teste / "0001_pdv_reconciliacao.sql"
        migration.write_text(migration.read_text(encoding="utf-8") + "\n-- alterada depois da aplicação\n", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "crie uma nova migração"):
            DatabaseManager(self.db_path, str(SCHEMA))
        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0], 9)

    def test_falha_de_migracao_reverte_ddl_e_nao_registra_versao(self):
        DatabaseManager(self.db_path, str(SCHEMA))
        (self.migrations_teste / "0010_falha_intencional.sql").write_text(
            "CREATE TABLE deve_ser_revertida(id INTEGER PRIMARY KEY);\nSELECT * FROM tabela_inexistente;\n",
            encoding="utf-8",
        )
        with self.assertRaises(sqlite3.OperationalError):
            DatabaseManager(self.db_path, str(SCHEMA))
        with sqlite3.connect(self.db_path) as conn:
            aplicada = conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
            tabela = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='deve_ser_revertida'"
            ).fetchone()
        self.assertEqual(aplicada, [(1,), (2,), (3,), (4,), (5,), (6,), (7,), (8,), (9,)])
        self.assertIsNone(tabela)

    def test_backup_e_restauracao_preservam_dados_e_versao_de_schema(self):
        db = DatabaseManager(self.db_path, str(SCHEMA))
        with db.atomic_tx() as conn:
            conn.execute(
                """INSERT INTO usuarios (nome,login,senha_hash,salt,perfil,criado_em)
                   VALUES ('Admin','admin-backup','hash','salt','ADMIN','2026-12-06')"""
            )
        backup_path = str(self.raiz / "backup.db")
        with db.connect() as origem, sqlite3.connect(backup_path) as destino:
            origem.backup(destino)
        restaurado = DatabaseManager(backup_path, str(SCHEMA))
        with restaurado.connect() as conn:
            usuario = conn.execute("SELECT nome,login FROM usuarios WHERE login='admin-backup'").fetchone()
            versoes = conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
        self.assertEqual(tuple(usuario), ("Admin", "admin-backup"))
        self.assertEqual([r[0] for r in versoes], [1, 2, 3, 4, 5, 6, 7, 8, 9])


if __name__ == "__main__":
    unittest.main()

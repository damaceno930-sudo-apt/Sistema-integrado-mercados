import hashlib
import hmac
import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path


MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


class DatabaseManager:
    """Gerenciador SQLite offline com WAL, foreign keys e migrações versionadas."""

    def __init__(self, db_path: str, schema_path: str | None = None):
        self.db_path = str(db_path)
        self.schema_path = str(schema_path) if schema_path else None
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        return conn

    @contextmanager
    def connect(self):
        conn = self._get_conn()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def atomic_tx(self):
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _executar_script(conn: sqlite3.Connection, sql: str) -> None:
        """Executa SQL multi-statement sem executescript, que faria commit implícito."""
        linhas: list[str] = []
        for linha in sql.splitlines():
            linhas.append(linha)
            trecho = "\n".join(linhas)
            if sqlite3.complete_statement(trecho):
                comando = trecho.strip()
                tem_sql = any(
                    item.strip() and not item.lstrip().startswith("--")
                    for item in linhas
                )
                if tem_sql and not comando.upper().startswith("PRAGMA "):
                    conn.execute(comando)
                linhas = []
        if any(item.strip() and not item.lstrip().startswith("--") for item in linhas):
            raise ValueError("Script SQL incompleto: falta ponto e vírgula final.")

    def _init_db(self) -> None:
        self.aplicar_schema()

    def aplicar_schema(self) -> None:
        """Aplica o bootstrap idempotente e depois todas as migrações pendentes.

        O schema.sql cria/garante as estruturas-base legadas. Alterações posteriores
        devem ser arquivos numerados em database/migrations; cada arquivo e seu
        registro de versão são aplicados na mesma transação. Reexecutar este método
        é seguro e também atualiza bancos restaurados de cópias anteriores.
        """
        if self.schema_path and Path(self.schema_path).exists():
            sql = Path(self.schema_path).read_text(encoding="utf-8")
            with self.connect() as conn:
                try:
                    conn.execute("BEGIN IMMEDIATE;")
                    self._executar_script(conn, sql)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
        self._aplicar_migracoes()

    def _aplicar_migracoes(self) -> None:
        MIGRATIONS_DIR.mkdir(parents=True, exist_ok=True)
        arquivos = sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql"))
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    nome TEXT NOT NULL,
                    checksum_sha256 TEXT NOT NULL,
                    aplicada_em TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
                )"""
            )
            conn.commit()

            for arquivo in arquivos:
                match = re.fullmatch(r"(\d{4})_(.+)\.sql", arquivo.name)
                if not match:
                    continue
                versao = int(match.group(1))
                nome = match.group(2)
                sql = arquivo.read_text(encoding="utf-8")
                checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()

                # O lock de escritor é obtido antes da leitura da versão: duas
                # inicializações concorrentes não executam a mesma migração juntas.
                conn.execute("BEGIN IMMEDIATE;")
                try:
                    aplicada = conn.execute(
                        "SELECT nome, checksum_sha256 FROM schema_migrations WHERE version=?",
                        (versao,),
                    ).fetchone()
                    if aplicada:
                        if aplicada["nome"] != nome or aplicada["checksum_sha256"] != checksum:
                            raise RuntimeError(
                                f"A migração {versao:04d} foi alterada após aplicação; "
                                "crie uma nova migração em vez de editar uma já aplicada."
                            )
                        conn.commit()
                        continue

                    self._executar_script(conn, sql)
                    conn.execute(
                        "INSERT INTO schema_migrations(version,nome,checksum_sha256) VALUES (?,?,?)",
                        (versao, nome, checksum),
                    )
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise

    @staticmethod
    def hash_secret(secret: str, salt: str | None = None) -> tuple[str, str]:
        salt_hex = salt or os.urandom(16).hex()
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            secret.encode("utf-8"),
            salt_hex.encode("utf-8"),
            100_000,
        )
        return dk.hex(), salt_hex

    @classmethod
    def verify_secret(cls, secret: str, expected_hash: str | None, salt: str | None) -> bool:
        if not expected_hash or not salt:
            return False
        calculado, _ = cls.hash_secret(secret, salt)
        # Correção auditoria: hashlib não tem compare_digest (AttributeError); o correto é hmac.compare_digest.
        return hmac.compare_digest(calculado, expected_hash)

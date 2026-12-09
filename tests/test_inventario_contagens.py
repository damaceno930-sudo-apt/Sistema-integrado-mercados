import tempfile
import unittest
from pathlib import Path

from database.db_manager import DatabaseManager
from modules.estoque.service import InventarioConflict, InventarioError, InventarioService

ROOT = Path(__file__).resolve().parents[1]


class InventarioContagensTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DatabaseManager(str(Path(self.tmp.name) / "teste.db"), str(ROOT / "database/schema.sql"))
        self.svc = InventarioService(self.db)
        with self.db.atomic_tx() as conn:
            self.usuario = conn.execute("INSERT INTO usuarios(nome,login,senha_hash,salt,perfil,criado_em) VALUES('Gerente','gerente','x','s','GERENTE','agora')").lastrowid
            ph, salt = self.db.hash_secret("654321")
            conn.execute("UPDATE usuarios SET pin_gerente_hash=?,pin_gerente_salt=? WHERE id=?", (ph,salt,self.usuario))
            self.produto = conn.execute("INSERT INTO produtos(codigo_interno,descricao,estoque_atual,atualizado_em) VALUES('INV-1','Item',10,'agora')").lastrowid
            self.produto_lote = conn.execute("INSERT INTO produtos(codigo_interno,descricao,estoque_atual,atualizado_em,controla_lote_validade) VALUES('INV-2','Lote',8,'agora',1)").lastrowid

    def tearDown(self):
        self.tmp.cleanup()

    def _contagem(self, q):
        cid = self.svc.abrir(self.usuario)["id"]
        self.svc.registrar_item(cid, self.usuario, self.produto, q)
        return cid

    def test_delta_positivo_negativo_zero_e_idempotencia(self):
        for q, delta in ((13,3),(7,-3),(10,0)):
            # saldo inicial/restaurado para cada exemplo
            with self.db.atomic_tx() as conn:
                conn.execute("UPDATE produtos SET estoque_atual=10 WHERE id=?", (self.produto,))
            cid = self._contagem(q)
            resultado = self.svc.aplicar(cid, self.usuario, "654321", "ajuste validado") if delta else self.svc.aplicar(cid, self.usuario)
            self.assertFalse(resultado["duplicada"])
            repetido = self.svc.aplicar(cid, self.usuario)
            self.assertTrue(repetido["duplicada"])
            with self.db.connect() as conn:
                saldo = conn.execute("SELECT estoque_atual FROM produtos WHERE id=?",(self.produto,)).fetchone()[0]
                movimentos = conn.execute("SELECT COUNT(*) FROM estoque_kardex WHERE referencia_id=?",(cid,)).fetchone()[0]
            self.assertEqual(saldo, q)
            self.assertEqual(movimentos, 1 if delta else 0)

    def test_divergencia_sem_pin_nao_aplica(self):
        cid = self._contagem(12)
        with self.assertRaisesRegex(InventarioError, "PIN gerencial"):
            self.svc.aplicar(cid, self.usuario)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT estoque_atual FROM produtos WHERE id=?",(self.produto,)).fetchone()[0], 10)

    def test_snapshot_alterado_requer_recontagem(self):
        cid = self._contagem(12)
        with self.db.atomic_tx() as conn:
            conn.execute("UPDATE produtos SET estoque_atual=11 WHERE id=?", (self.produto,))
        with self.assertRaises(InventarioConflict):
            self.svc.aplicar(cid, self.usuario, "654321", "ajuste")

    def test_erro_apos_primeiro_movimento_rollback_completo(self):
        cid = self._contagem(12)
        with self.db.atomic_tx() as conn:
            outro = conn.execute("INSERT INTO produtos(codigo_interno,descricao,estoque_atual,atualizado_em) VALUES('INV-3','Falha',4,'agora')").lastrowid
            conn.execute("INSERT INTO inventario_contagem_itens(contagem_id,produto_id,saldo_snapshot,quantidade_contada,contado_por,contado_em) VALUES(?,?,?,?,?,?)", (cid,outro,4,5,self.usuario,'agora'))
            conn.execute("CREATE TRIGGER falhar_segundo_ajuste BEFORE UPDATE OF estoque_atual ON produtos WHEN OLD.id=? BEGIN SELECT RAISE(ABORT,'falha injetada'); END".replace("?", str(outro)))
        with self.assertRaises(Exception):
            self.svc.aplicar(cid, self.usuario, "654321", "ajuste")
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT estoque_atual FROM produtos WHERE id=?",(self.produto,)).fetchone()[0],10)
            self.assertEqual(conn.execute("SELECT estoque_atual FROM produtos WHERE id=?",(outro,)).fetchone()[0],4)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM estoque_kardex WHERE referencia_id=?",(cid,)).fetchone()[0],0)

    def test_produto_controlado_por_lote_e_bloqueado(self):
        cid = self.svc.abrir(self.usuario)["id"]
        with self.assertRaisesRegex(InventarioError, "lote/validade"):
            self.svc.registrar_item(cid,self.usuario,self.produto_lote,8)


if __name__ == "__main__":
    unittest.main()

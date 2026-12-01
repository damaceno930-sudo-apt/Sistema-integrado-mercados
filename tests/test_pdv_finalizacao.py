import tempfile
import unittest
from pathlib import Path
from database.db_manager import DatabaseManager
from modules.pdv_service import PdvService, PdvError

SCHEMA = Path(__file__).resolve().parents[1] / "database" / "schema.sql"

class TestFinalizacaoPdv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DatabaseManager(str(Path(self.tmp.name) / "teste.db"), str(SCHEMA))
        with self.db.atomic_tx() as c:
            c.execute("INSERT INTO usuarios (nome,login,senha_hash,salt,perfil,criado_em) VALUES ('Caixa','caixa','x','x','VENDEDOR','2026-01-01')")
            self.usuario = c.execute("SELECT id FROM usuarios WHERE login='caixa'").fetchone()[0]
            c.execute("INSERT INTO vendedores (usuario_id,nome,desconto_max_percentual) VALUES (?,?,?)", (self.usuario,'Caixa',10))
            c.execute("INSERT INTO produtos (codigo_interno,descricao,unidade,preco_venda,estoque_atual,atualizado_em) VALUES ('001','Arroz','UN',10,5,'2026-01-01')")
            self.produto = c.execute("SELECT id FROM produtos").fetchone()[0]
        self.svc = PdvService(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def payload(self, **extra):
        d = {"uuid_local":"12345678-1234-4234-9234-123456789abc", "terminal_id":"CAIXA-01",
             "itens":[{"produto_id":self.produto,"quantidade":2,"preco_unitario":0.01}],
             "pagamentos":[{"forma_pagamento":"DINHEIRO","valor":20}], "troco":0}
        d.update(extra)
        return d

    def test_finaliza_com_preco_do_servidor_e_baixa_estoque(self):
        r = self.svc.finalizar_venda(self.usuario, self.payload())
        self.assertEqual(r["total"], 20)
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT estoque_atual FROM produtos WHERE id=?", (self.produto,)).fetchone()[0], 3)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM estoque_kardex WHERE referencia_id=?", (r["venda_id"],)).fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT preco_unitario FROM venda_itens WHERE venda_id=?", (r["venda_id"],)).fetchone()[0], 10)

    def test_bloqueia_estoque_insuficiente_sem_gravar(self):
        with self.assertRaisesRegex(PdvError, "Estoque insuficiente"):
            self.svc.finalizar_venda(self.usuario, self.payload(itens=[{"produto_id":self.produto,"quantidade":6}]))
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM vendas").fetchone()[0], 0)

    def test_bloqueia_desconto_acima_do_limite_individual(self):
        with self.assertRaisesRegex(PdvError, "excede o limite individual"):
            self.svc.finalizar_venda(self.usuario, self.payload(desconto_percentual=11, pagamentos=[{"forma_pagamento":"DINHEIRO","valor":18}]))

    def test_aceita_troco_informado_separadamente(self):
        r = self.svc.finalizar_venda(self.usuario, self.payload(troco=5))
        self.assertEqual(r["troco"], 5)

    def test_idempotencia_na_reenvio(self):
        primeira = self.svc.finalizar_venda(self.usuario, self.payload())
        segunda = self.svc.finalizar_venda(self.usuario, self.payload())
        self.assertEqual(primeira["venda_id"], segunda["venda_id"])
        self.assertFalse(primeira["duplicada"])
        self.assertTrue(segunda["duplicada"])
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM vendas").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT estoque_atual FROM produtos WHERE id=?", (self.produto,)).fetchone()[0], 3)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM venda_itens").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM venda_pagamentos").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM estoque_kardex WHERE referencia_id=?", (primeira["venda_id"],)).fetchone()[0], 1)

    def test_nao_simula_pagamento_eletronico(self):
        with self.assertRaisesRegex(PdvError, "Somente pagamento em dinheiro"):
            self.svc.finalizar_venda(self.usuario, self.payload(pagamentos=[{"forma_pagamento":"PIX","valor":20}]))

if __name__ == "__main__":
    unittest.main()

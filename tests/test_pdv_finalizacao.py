import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from database.db_manager import DatabaseManager
from modules.pdv_service import PdvService, PdvError
from modules.pdv.service import PdvConflict
from modules.caixa.service import CaixaService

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
        self.sessao = CaixaService(self.db).abrir("CAIXA-01", self.usuario, 0)["sessao_caixa_id"]
        self.svc = PdvService(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def payload(self, **extra):
        d = {"uuid_local":"12345678-1234-4234-9234-123456789abc", "terminal_id":"CAIXA-01",
             "sessao_caixa_id":self.sessao,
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

    def test_aceita_desconto_exatamente_no_limite_cadastrado(self):
        resultado = self.svc.finalizar_venda(
            self.usuario,
            self.payload(desconto_percentual=10, pagamentos=[{"forma_pagamento": "DINHEIRO", "valor": 18}]),
        )
        self.assertEqual(resultado["total"], 18)
        self.assertEqual(resultado["desconto"], 2)

    def test_bloqueia_venda_quando_estoque_ja_esta_negativo(self):
        with self.db.atomic_tx() as c:
            c.execute("UPDATE produtos SET estoque_atual=-0.5, permite_fracionado=1 WHERE id=?", (self.produto,))
        dados = self.payload(
            itens=[{"produto_id": self.produto, "quantidade": 0.25}],
            pagamentos=[{"forma_pagamento": "DINHEIRO", "valor": 2.5}],
        )
        with self.assertRaisesRegex(PdvError, "Estoque insuficiente"):
            self.svc.finalizar_venda(self.usuario, dados)
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM vendas").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT estoque_atual FROM produtos WHERE id=?", (self.produto,)).fetchone()[0], -0.5)

    def test_aceita_troco_informado_separadamente(self):
        r = self.svc.finalizar_venda(self.usuario, self.payload(troco=5, valor_recebido_dinheiro=25))
        self.assertEqual(r["troco"], 5)
        self.assertEqual(r["valor_recebido_dinheiro"], 25)
        with self.db.connect() as c:
            linha = c.execute("SELECT total_liquido,troco,valor_recebido FROM vendas WHERE id=?", (r["venda_id"],)).fetchone()
        self.assertEqual(tuple(linha), (20, 5, 25))

    def test_rejeita_valor_recebido_inconsistente_com_troco(self):
        with self.assertRaisesRegex(PdvError, "valor recebido deve ser igual"):
            self.svc.finalizar_venda(self.usuario, self.payload(troco=5, valor_recebido_dinheiro=24))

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

    def test_nova_venda_exige_sessao_de_caixa(self):
        with self.assertRaisesRegex(PdvError, "sessão de caixa"):
            self.svc.finalizar_venda(self.usuario, self.payload(sessao_caixa_id=None))

    def test_repeticao_idempotente_apos_fechamento_nao_duplica(self):
        payload = self.payload()
        primeira = self.svc.finalizar_venda(self.usuario, payload)
        CaixaService(self.db).fechar(
            self.sessao, self.usuario,
            {"DINHEIRO": 20, "PIX": 0, "DEBITO": 0, "CREDITO": 0, "VOUCHER": 0},
        )
        repetida = self.svc.finalizar_venda(self.usuario, payload)
        self.assertTrue(repetida["duplicada"])
        self.assertEqual(repetida["venda_id"], primeira["venda_id"])

    def test_soma_linhas_repetidas_do_produto_antes_de_validar_estoque(self):
        dados = self.payload(
            itens=[{"produto_id": self.produto, "quantidade": 3}, {"produto_id": self.produto, "quantidade": 3}],
            pagamentos=[{"forma_pagamento": "DINHEIRO", "valor": 60}],
        )
        with self.assertRaisesRegex(PdvError, "Estoque insuficiente"):
            self.svc.finalizar_venda(self.usuario, dados)
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM vendas").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT estoque_atual FROM produtos WHERE id=?", (self.produto,)).fetchone()[0], 5)

    def test_uuid_existente_com_conteudo_divergente_gera_conflito(self):
        dados = self.payload()
        primeira = self.svc.finalizar_venda(self.usuario, dados)
        divergente = self.payload(
            itens=[{"produto_id": self.produto, "quantidade": 1}],
            pagamentos=[{"forma_pagamento": "DINHEIRO", "valor": 10}],
        )
        with self.assertRaises(PdvConflict):
            self.svc.finalizar_venda(self.usuario, divergente)
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM vendas").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT id FROM vendas").fetchone()[0], primeira["venda_id"])
            self.assertEqual(c.execute("SELECT estoque_atual FROM produtos WHERE id=?", (self.produto,)).fetchone()[0], 3)

    def test_corrida_por_ultimo_estoque_nao_vende_mais_que_o_saldo(self):
        with self.db.atomic_tx() as c:
            c.execute("UPDATE produtos SET estoque_atual=1 WHERE id=?", (self.produto,))
        barreira = threading.Barrier(3)
        resultados = []
        trava = threading.Lock()

        def vender(uuid_local):
            dados = self.payload(uuid_local=uuid_local, itens=[{"produto_id": self.produto, "quantidade": 1}],
                                 pagamentos=[{"forma_pagamento": "DINHEIRO", "valor": 10}])
            barreira.wait()
            try:
                self.svc.finalizar_venda(self.usuario, dados)
                resultado = "aceita"
            except PdvError:
                resultado = "recusada"
            with trava:
                resultados.append(resultado)

        threads = [
            threading.Thread(target=vender, args=(f"82345678-1234-4234-9234-123456789ab{i}",))
            for i in range(2)
        ]
        for thread in threads:
            thread.start()
        barreira.wait()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive(), "a operação concorrente ficou bloqueada")
        self.assertCountEqual(resultados, ["aceita", "recusada"])
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM vendas").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT estoque_atual FROM produtos WHERE id=?", (self.produto,)).fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM estoque_kardex").fetchone()[0], 1)

    def test_falha_no_kardex_reverte_venda_pagamento_e_baixa(self):
        with self.db.atomic_tx() as c:
            c.execute("""CREATE TRIGGER falha_kardex BEFORE INSERT ON estoque_kardex
                        BEGIN SELECT RAISE(ABORT, 'falha de teste'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.svc.finalizar_venda(self.usuario, self.payload())
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM vendas").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM venda_itens").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM venda_pagamentos").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT estoque_atual FROM produtos WHERE id=?", (self.produto,)).fetchone()[0], 5)

if __name__ == "__main__":
    unittest.main()

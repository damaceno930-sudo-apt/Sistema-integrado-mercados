import tempfile
import unittest
from pathlib import Path

from core.auditoria_correcoes import AuditoriaErro, ServicoAuditoriaCorrecoes
from database.db_manager import DatabaseManager
from modules.caixa.service import CaixaService
from modules.configuracoes.service import ConfiguracoesService
from modules.pdv.cancelamento_service import VendaCancelamentoError, VendaCancelamentoService
from modules.pdv.service import PdvService

SCHEMA = Path(__file__).resolve().parents[1] / "database" / "schema.sql"


class TestDevolucaoVinculada(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DatabaseManager(str(Path(self.tmp.name) / "devolucao.db"), str(SCHEMA))
        cfg = ConfiguracoesService(self.db, pasta_backups=str(Path(self.tmp.name) / "backups"))
        cfg.criar_usuario_admin({"nome": "Admin", "login": "admin-dev", "senha": "senha-admin", "perfil": "ADMIN", "pin_gerente": "9999"})
        with self.db.atomic_tx() as conn:
            self.usuario = int(conn.execute("SELECT id FROM usuarios WHERE login='admin-dev'").fetchone()[0])
            conn.execute("INSERT INTO vendedores(usuario_id,nome,desconto_max_percentual) VALUES(?,?,?)", (self.usuario, "Admin", 0))
            conn.execute("""INSERT INTO produtos(codigo_interno,descricao,unidade,preco_custo,preco_venda,estoque_atual,atualizado_em)
                           VALUES('D-1','Produto devolução','UN',5,10,5,'2026-12-09')""")
            self.produto = int(conn.execute("SELECT id FROM produtos WHERE codigo_interno='D-1'").fetchone()[0])
        self.sessao = CaixaService(self.db).abrir("CAIXA-01", self.usuario, 0)["sessao_caixa_id"]
        self.venda = PdvService(self.db).finalizar_venda(self.usuario, {
            "uuid_local": "dcf516ab-e0b5-4730-95fb-4999987a00f5", "terminal_id": "CAIXA-01",
            "sessao_caixa_id": self.sessao,
            "itens": [{"produto_id": self.produto, "quantidade": 2}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 20}], "troco": 0,
        })
        with self.db.connect() as conn:
            self.venda_item = int(conn.execute("SELECT id FROM venda_itens WHERE venda_id=?", (self.venda["venda_id"],)).fetchone()[0])
        self.aud = ServicoAuditoriaCorrecoes(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def _devolver(self, quantidade, chave="devolucao-1", preco=999):
        return self.aud.processar_devolucao_completa(
            self.usuario, [{"produto_id": self.produto, "venda_item_id": self.venda_item,
                            "quantidade": quantidade, "preco_unitario": preco}],
            "TROCA_DIRETA", "Devolução teste", pin_gerente="9999",
            venda_origem_id=self.venda["venda_id"], sessao_caixa_id=self.sessao,
            chave_idempotencia=chave,
        )

    def test_reembolso_vinculado_usa_total_original_e_nao_preco_enviado(self):
        resultado = self._devolver(1)
        self.assertEqual(resultado["valor_total_devolvido"], 10.0)
        with self.db.connect() as conn:
            saldo = conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (self.produto,)).fetchone()[0]
            item = conn.execute("SELECT quantidade,valor_centavos FROM devolucao_itens WHERE venda_item_id=?", (self.venda_item,)).fetchone()
        self.assertEqual(saldo, 4)
        self.assertEqual(tuple(item), (1.0, 1000))

    def test_limite_devolvido_cumulativo_nao_excede_quantidade_vendida(self):
        self._devolver(1)
        self._devolver(1, chave="devolucao-2")
        with self.assertRaisesRegex(AuditoriaErro, "excede o que foi vendido"):
            self._devolver(0.01, chave="devolucao-3")
        with self.db.connect() as conn:
            saldo = conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (self.produto,)).fetchone()[0]
            total = conn.execute("SELECT SUM(valor_centavos) FROM devolucao_itens WHERE venda_item_id=?", (self.venda_item,)).fetchone()[0]
        self.assertEqual(saldo, 5)
        self.assertEqual(total, 2000)

    def test_chave_idempotente_retorna_resultado_sem_repor_estoque_duas_vezes(self):
        primeira = self._devolver(1)
        repetida = self._devolver(1)
        self.assertEqual(primeira, repetida)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (self.produto,)).fetchone()[0], 4)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM devolucoes").fetchone()[0], 1)
        with self.assertRaisesRegex(AuditoriaErro, "dados diferentes"):
            self._devolver(0.5)

    def test_cancelamento_integral_bloqueado_depois_de_devolucao_parcial(self):
        self._devolver(1)
        with self.assertRaisesRegex(VendaCancelamentoError, "já tem devolução parcial"):
            VendaCancelamentoService(self.db).cancelar(
                self.venda["venda_id"], self.usuario, "9999", "Cancelamento", self.sessao
            )

    def test_devolucao_de_produto_controlado_repoe_lote_original(self):
        with self.db.atomic_tx() as conn:
            produto_lote = int(conn.execute(
                """INSERT INTO produtos(codigo_interno,descricao,unidade,preco_custo,preco_venda,estoque_atual,
                   controla_lote_validade,atualizado_em) VALUES('LOT-1','Produto lote','UN',4,8,3,1,'2026-12-09')"""
            ).lastrowid)
            lote = int(conn.execute(
                """INSERT INTO estoque_lotes(produto_id,lote_codigo,data_validade,custo_unitario,quantidade_recebida,
                   quantidade_disponivel,origem) VALUES(?,'LOTE-A','2030-12-31',4,3,3,'RECEBIMENTO')""",
                (produto_lote,),
            ).lastrowid)
        venda = PdvService(self.db).finalizar_venda(self.usuario, {
            "uuid_local": "2fb96ed7-0c94-433d-8c01-136eb5513880", "terminal_id": "CAIXA-01",
            "sessao_caixa_id": self.sessao,
            "itens": [{"produto_id": produto_lote, "quantidade": 2}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 16}], "troco": 0,
        })
        with self.db.connect() as conn:
            venda_item = int(conn.execute("SELECT id FROM venda_itens WHERE venda_id=?", (venda["venda_id"],)).fetchone()[0])
        resultado = self.aud.processar_devolucao_completa(
            self.usuario, [{"produto_id": produto_lote, "venda_item_id": venda_item, "quantidade": 1}],
            "TROCA_DIRETA", "Retorno de lote", pin_gerente="9999", venda_origem_id=venda["venda_id"],
        )
        self.assertEqual(resultado["valor_total_devolvido"], 8)
        with self.db.connect() as conn:
            saldo_lote = conn.execute("SELECT quantidade_disponivel FROM estoque_lotes WHERE id=?", (lote,)).fetchone()[0]
            kardex = conn.execute(
                "SELECT lote_id,quantidade FROM estoque_kardex WHERE referencia_tipo='DEVOLUCAO' AND referencia_id=?",
                (venda["venda_id"],),
            ).fetchone()
        self.assertEqual(saldo_lote, 2)
        self.assertEqual(tuple(kardex), (lote, 1.0))


if __name__ == "__main__":
    unittest.main()

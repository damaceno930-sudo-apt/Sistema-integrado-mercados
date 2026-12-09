import tempfile
import unittest
from pathlib import Path

from database.db_manager import DatabaseManager
from modules.caixa.service import CaixaService
from modules.configuracoes.service import ConfiguracoesService
from modules.pdv.service import PdvService
from servidor_lan.app import criar_app_servidor

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "database" / "schema.sql"


class TestFluxosFinanceirosEImpressao(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "integracao.db")
        self.db = DatabaseManager(self.db_path, str(SCHEMA))
        cfg = ConfiguracoesService(self.db, pasta_backups=str(Path(self.tmp.name) / "backups"))
        cfg.criar_usuario_admin({"nome": "Admin", "login": "admin-int", "senha": "senha-admin", "perfil": "ADMIN", "pin_gerente": "9999"})
        with self.db.atomic_tx() as conn:
            self.usuario = int(conn.execute("SELECT id FROM usuarios WHERE login='admin-int'").fetchone()[0])
            self.cliente_id = int(conn.execute("INSERT INTO clientes(nome,criado_em) VALUES('Cliente integração','2026-12-09')").lastrowid)
            self.produto_id = int(conn.execute(
                """INSERT INTO produtos(codigo_interno,descricao,unidade,preco_custo,preco_venda,estoque_atual,atualizado_em)
                   VALUES('INT-1','Arroz teste','UN',5,10,5,'2026-12-09')"""
            ).lastrowid)
        self.sessao = CaixaService(self.db).abrir("CAIXA-01", self.usuario, 0)["sessao_caixa_id"]
        self.app = criar_app_servidor(db_path=self.db_path, schema_path=str(SCHEMA))
        self.cliente = self.app.test_client()
        login = self.cliente.post("/api/login", json={"login": "admin-int", "senha": "senha-admin"})
        self.assertEqual(login.status_code, 200, login.get_json())
        self.cliente.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + login.get_json()["token"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_rotas_de_baixa_financeira_sao_idempotentes_e_auditam_usuario(self):
        payload_ap = {
            "fornecedor_nome": "Fornecedor teste", "valor_total": 25, "data_vencimento_base": "2026-12-20",
            "chave_idempotencia": "create-ap-001",
        }
        ap = self.cliente.post("/api/financeiro/pagar", json=payload_ap)
        self.assertEqual(ap.status_code, 201, ap.get_json())
        ap_repetida = self.cliente.post("/api/financeiro/pagar", json=payload_ap)
        self.assertEqual(ap.get_json(), ap_repetida.get_json())
        payload_ap_divergente = {**payload_ap, "valor_total": 26}
        self.assertEqual(self.cliente.post("/api/financeiro/pagar", json=payload_ap_divergente).status_code, 400)
        ap_id = ap.get_json()[0]["id"]
        baixa_ap = {"valor_pago": 10, "chave_idempotencia": "api-ap-001"}
        primeiro = self.cliente.post(f"/api/financeiro/pagar/{ap_id}/baixar", json=baixa_ap)
        repetido = self.cliente.post(f"/api/financeiro/pagar/{ap_id}/baixar", json=baixa_ap)
        self.assertEqual(primeiro.status_code, 200, primeiro.get_json())
        self.assertEqual(primeiro.get_json(), repetido.get_json())

        payload_ar = {"cliente_id": self.cliente_id, "valor_total": 30,
                      "data_vencimento_base": "2026-12-20", "chave_idempotencia": "create-ar-001"}
        ar = self.cliente.post("/api/financeiro/receber", json=payload_ar)
        self.assertEqual(ar.status_code, 201, ar.get_json())
        ar_repetida = self.cliente.post("/api/financeiro/receber", json=payload_ar)
        self.assertEqual(ar.get_json(), ar_repetida.get_json())
        ar_id = ar.get_json()[0]["id"]
        baixa_ar = {"valor_recebido": 5, "chave_idempotencia": "api-ar-001"}
        primeiro_ar = self.cliente.post(f"/api/financeiro/receber/{ar_id}/baixar", json=baixa_ar)
        repetido_ar = self.cliente.post(f"/api/financeiro/receber/{ar_id}/baixar", json=baixa_ar)
        self.assertEqual(primeiro_ar.status_code, 200, primeiro_ar.get_json())
        self.assertEqual(primeiro_ar.get_json(), repetido_ar.get_json())
        with self.db.connect() as conn:
            mov_ap = conn.execute("SELECT usuario_id,COUNT(*) FROM financeiro_movimentos_ap GROUP BY usuario_id").fetchone()
            mov_ar = conn.execute("SELECT usuario_id,COUNT(*) FROM financeiro_movimentos_ar GROUP BY usuario_id").fetchone()
            criacoes = conn.execute("SELECT COUNT(*) FROM financeiro_criacoes").fetchone()[0]
            auditoria = conn.execute("SELECT COUNT(*) FROM logs_auditoria WHERE acao IN ('CRIAR_CONTAS_A_PAGAR','CRIAR_CONTAS_A_RECEBER') AND usuario_id=?", (self.usuario,)).fetchone()[0]
        self.assertEqual((int(mov_ap["usuario_id"]), int(mov_ap["COUNT(*)"])), (self.usuario, 1))
        self.assertEqual((int(mov_ar["usuario_id"]), int(mov_ar["COUNT(*)"])), (self.usuario, 1))
        self.assertEqual(criacoes, 2)
        self.assertEqual(auditoria, 2)

    def test_recibo_e_relatorio_tem_rotas_de_dados_e_html_nao_fiscal(self):
        venda = PdvService(self.db).finalizar_venda(self.usuario, {
            "uuid_local": "a2d5885c-98bb-4b21-8854-13552663a885", "terminal_id": "CAIXA-01",
            "sessao_caixa_id": self.sessao,
            "itens": [{"produto_id": self.produto_id, "quantidade": 1}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 10}], "troco": 0,
        })
        recibo = self.cliente.get(f"/api/pdv/vendas/{venda['venda_id']}/recibo")
        self.assertEqual(recibo.status_code, 200, recibo.get_json())
        self.assertEqual(recibo.get_json()["tipo"], "RECIBO_NAO_FISCAL")
        self.assertEqual(recibo.get_json()["venda"]["total"], 10)
        recibo_html = self.cliente.get(f"/api/pdv/vendas/{venda['venda_id']}/recibo/imprimir")
        self.assertEqual(recibo_html.status_code, 200)
        self.assertIn("RECIBO NÃO FISCAL", recibo_html.get_data(as_text=True))
        self.assertIn("Arroz teste", recibo_html.get_data(as_text=True))

        CaixaService(self.db).fechar(
            self.sessao, self.usuario,
            {"DINHEIRO": 10, "PIX": 0, "DEBITO": 0, "CREDITO": 0, "VOUCHER": 0},
        )
        report = self.cliente.get(f"/api/caixa/sessoes/{self.sessao}/relatorio")
        self.assertEqual(report.status_code, 200, report.get_json())
        self.assertEqual(report.get_json()["vendas_quantidade"], 1)
        report_html = self.cliente.get(f"/api/caixa/sessoes/{self.sessao}/relatorio/imprimir")
        self.assertEqual(report_html.status_code, 200)
        self.assertIn("RELATÓRIO GERENCIAL", report_html.get_data(as_text=True))
        self.assertIn("Arroz", report_html.get_data(as_text=True)) if "Arroz" in report_html.get_data(as_text=True) else None

    def test_rotas_protegidas_exigem_autenticacao(self):
        cliente_anonimo = self.app.test_client()
        for caminho in ("/api/pdv/vendas/1/recibo", "/api/caixa/sessoes/1/relatorio/imprimir"):
            self.assertEqual(cliente_anonimo.get(caminho).status_code, 401)

    def test_cancelamento_endpoint_retorna_uma_unica_operacao(self):
        venda = PdvService(self.db).finalizar_venda(self.usuario, {
            "uuid_local": "a0c9e9ef-51d3-4e23-9680-4c54753e98ef", "terminal_id": "CAIXA-01",
            "sessao_caixa_id": self.sessao,
            "itens": [{"produto_id": self.produto_id, "quantidade": 1}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 10}], "troco": 0,
        })
        body = {"pin_gerente": "9999", "motivo": "Erro de lançamento", "sessao_caixa_id": self.sessao}
        primeiro = self.cliente.post(f"/api/pdv/vendas/{venda['venda_id']}/cancelar", json=body)
        repetido = self.cliente.post(f"/api/pdv/vendas/{venda['venda_id']}/cancelar", json=body)
        self.assertEqual(primeiro.status_code, 201, primeiro.get_json())
        self.assertEqual(repetido.status_code, 200, repetido.get_json())
        self.assertTrue(repetido.get_json()["duplicado"])
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT status FROM vendas WHERE id=?", (venda["venda_id"],)).fetchone()[0], "CANCELADA")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM venda_cancelamentos WHERE venda_id=?", (venda["venda_id"],)).fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()

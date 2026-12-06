"""Testes das correções da auditoria (cada teste falha na versão auditada e passa na corrigida)."""
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from core.auditoria_correcoes import AuditoriaErro, ServicoAuditoriaCorrecoes
from database.db_manager import DatabaseManager
from modules.cadastros.service import CadastrosError, CadastrosService
from modules.configuracoes.service import ConfiguracoesError, ConfiguracoesService
from modules.crm.service import CrmError, CrmService
from modules.financeiro.service import FinanceiroError, FinanceiroService

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = str(ROOT / "database" / "schema.sql")


class BaseComBanco(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "mercado_test.db")
        self.db = DatabaseManager(db_path=self.db_path, schema_path=SCHEMA)
        self.cfg = ConfiguracoesService(self.db, pasta_backups=str(Path(self.tmp.name) / "backups"))
        self.admin = self.cfg.criar_usuario_admin(
            {"nome": "Admin", "login": "admin", "senha": "123", "perfil": "ADMIN", "pin_gerente": "9999"}
        )
        self.ger = self.cfg.criar_usuario_admin(
            {"nome": "Gerente", "login": "ger", "senha": "123", "perfil": "GERENTE", "pin_gerente": "1111"},
            pin_admin="9999",
        )

    def tearDown(self):
        self.tmp.cleanup()


class TestSegurancaUsuarios(BaseComBanco):
    def test_verify_secret_funciona(self):
        h, s = DatabaseManager.hash_secret("4321")
        self.assertTrue(DatabaseManager.verify_secret("4321", h, s))
        self.assertFalse(DatabaseManager.verify_secret("0000", h, s))

    def test_gerente_nao_cria_admin_mas_admin_cria(self):
        with self.assertRaises(ConfiguracoesError):
            self.cfg.criar_usuario_admin(
                {"nome": "X", "login": "x", "senha": "1", "perfil": "ADMIN"}, pin_admin="1111"
            )
        novo = self.cfg.criar_usuario_admin(
            {"nome": "Y", "login": "y", "senha": "1", "perfil": "ADMIN"}, pin_admin="9999"
        )
        self.assertEqual(novo["perfil"], "ADMIN")

    def test_gerente_nao_promove_nem_mexe_em_admin(self):
        op = self.cfg.criar_usuario_admin(
            {"nome": "Op", "login": "op", "senha": "1", "perfil": "OPERADOR"}, pin_admin="1111"
        )
        with self.assertRaises(ConfiguracoesError):
            self.cfg.definir_permissoes_usuario(op["id"], {}, pin_admin="1111", novo_perfil="ADMIN")
        with self.assertRaises(ConfiguracoesError):
            self.cfg.definir_permissoes_usuario(op["id"], {"ADMIN_BACKUP_DADOS": True}, pin_admin="1111")
        with self.assertRaises(ConfiguracoesError):
            self.cfg.definir_permissoes_usuario(self.admin["id"], {}, pin_admin="1111", ativo=False)

    def test_ultimo_admin_nao_pode_ser_desativado_nem_rebaixado(self):
        with self.assertRaises(ConfiguracoesError):
            self.cfg.definir_permissoes_usuario(self.admin["id"], {}, pin_admin="9999", ativo=False)
        with self.assertRaises(ConfiguracoesError):
            self.cfg.definir_permissoes_usuario(self.admin["id"], {}, pin_admin="9999", novo_perfil="GERENTE")

    def test_tipos_invalidos_viram_erro_de_negocio(self):
        with self.assertRaises(ConfiguracoesError):
            self.cfg.definir_permissoes_usuario(self.ger["id"], ["CAIXA_SANGRIA"], pin_admin="9999")
        with self.assertRaises(ConfiguracoesError):
            self.cfg.definir_permissoes_usuario(self.ger["id"], {}, pin_admin="9999", ativo="false")

    def test_primeiro_usuario_deve_ser_admin_com_pin(self):
        db2 = DatabaseManager(str(Path(self.tmp.name) / "vazio.db"), SCHEMA)
        cfg2 = ConfiguracoesService(db2, pasta_backups=str(Path(self.tmp.name) / "bk2"))
        with self.assertRaises(ConfiguracoesError):
            cfg2.criar_usuario_admin({"nome": "Op", "login": "op", "senha": "1", "perfil": "OPERADOR"})
        with self.assertRaises(ConfiguracoesError):
            cfg2.criar_usuario_admin({"nome": "A", "login": "a", "senha": "1", "perfil": "ADMIN"})
        ok = cfg2.criar_usuario_admin(
            {"nome": "A", "login": "a", "senha": "1", "perfil": "ADMIN", "pin_gerente": "1234"}
        )
        self.assertEqual(ok["perfil"], "ADMIN")


class TestBackupECsv(BaseComBanco):
    def test_backup_e_exportacao_ficam_na_pasta_de_backups(self):
        fora = str(Path(self.tmp.name) / "fora" / "x.sqlite")
        with self.assertRaises(ConfiguracoesError):
            self.cfg.gerar_backup_sqlite(fora)
        with self.assertRaises(ConfiguracoesError):
            self.cfg.gerar_backup_sqlite("../escapou.sqlite")
        self.assertFalse(Path(fora).exists())
        with self.assertRaises(ConfiguracoesError):
            self.cfg.exportar_tabela_csv("clientes", caminho_csv=str(Path(self.tmp.name) / "fora.csv"))
        dentro = self.cfg.gerar_backup_sqlite("meu_backup.sqlite")
        self.assertTrue(Path(dentro["arquivo"]).exists())
        self.assertEqual(Path(dentro["arquivo"]).parent, (Path(self.tmp.name) / "backups").resolve())

    def test_backups_seguidos_nao_se_sobrescrevem(self):
        a = self.cfg.gerar_backup_sqlite()
        b = self.cfg.gerar_backup_sqlite()
        self.assertNotEqual(a["arquivo"], b["arquivo"])
        self.assertTrue(Path(a["arquivo"]).exists() and Path(b["arquivo"]).exists())

    def test_restaurar_rejeita_arquivo_invalido_e_preserva_banco(self):
        lixo = Path(self.tmp.name) / "lixo.bin"
        lixo.write_bytes(b"isto nao e sqlite" * 50)
        with self.assertRaises(ConfiguracoesError):
            self.cfg.restaurar_backup_sqlite(str(lixo), "9999")

        outro = Path(self.tmp.name) / "outro.sqlite"
        c = sqlite3.connect(str(outro))
        c.execute("CREATE TABLE qualquer (a INTEGER)")
        c.commit()
        c.close()
        with self.assertRaises(ConfiguracoesError):
            self.cfg.restaurar_backup_sqlite(str(outro), "9999")

        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0], 2)

    def test_restaurar_funciona_e_exige_admin(self):
        cad = CadastrosService(self.db)
        bkp = self.cfg.gerar_backup_sqlite()
        cad.cadastrar_produto({"codigo_interno": "NOVO1", "descricao": "Depois do backup"})
        with self.assertRaises(ConfiguracoesError):
            self.cfg.restaurar_backup_sqlite(bkp["arquivo"], "1111")  # PIN de gerente não restaura
        res = self.cfg.restaurar_backup_sqlite(bkp["arquivo"], "9999")
        self.assertEqual(res["status"], "RESTAURADO")
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM produtos").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0], 2)
        self.assertTrue(Path(res["backup_seguranca_anterior"]).exists())

    def test_csv_exportado_neutraliza_formulas(self):
        CrmService(self.db).cadastrar_cliente({"nome": "=1+1"})
        exp = self.cfg.exportar_tabela_csv("clientes")
        texto = Path(exp["arquivo_csv"]).read_text(encoding="utf-8-sig")
        self.assertIn("'=1+1", texto)

    def test_importar_produtos_erros_de_dado_sao_erros_de_negocio(self):
        base = Path(self.tmp.name)
        for i, (conteudo, nome) in enumerate([
            ("codigo_interno;descricao;preco_venda\nA1;Arroz;abc\n", "texto"),
            ("codigo_interno;descricao;preco_venda\nA1;Arroz;nan\n", "nan"),
            ("codigo_interno;descricao;preco_venda\nA1;Arroz;-5\n", "negativo"),
        ]):
            arq = base / f"p{i}.csv"
            arq.write_text(conteudo, encoding="utf-8")
            with self.assertRaises(ConfiguracoesError, msg=nome):
                self.cfg.importar_produtos_csv(str(arq), "9999")
        dup = base / "dup.csv"
        dup.write_text(
            "codigo_interno;descricao;preco_venda;ean_gtin\nA1;Arroz;5;789\nA2;Feijao;6;789\n", encoding="utf-8"
        )
        with self.assertRaises(ConfiguracoesError):
            self.cfg.importar_produtos_csv(str(dup), "9999")
        with self.db.connect() as conn:  # a importação é atômica: nada ficou gravado
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM produtos").fetchone()[0], 0)


class TestCadastrosFinanceiroAuditoria(BaseComBanco):
    def test_cpf_mascarado_e_sem_mascara_sao_o_mesmo_cliente(self):
        crm = CrmService(self.db)
        crm.cadastrar_cliente({"nome": "Maria", "cpf_cnpj": "123.456.789-01"})
        with self.assertRaises(CrmError):
            crm.cadastrar_cliente({"nome": "Maria 2", "cpf_cnpj": "12345678901"})
        with self.assertRaises(CrmError):
            crm.cadastrar_cliente({"nome": "Lista", "lista_preco_id": 999})
        with self.assertRaises(CrmError):
            crm.cadastrar_cliente({"nome": "Limite", "limite_credito": "abc"})
        with self.assertRaises(CrmError):
            crm.cadastrar_cliente({"nome": "Limite", "limite_credito": float("inf")})

    def test_produto_duplicado_e_numeros_invalidos(self):
        cad = CadastrosService(self.db)
        cad.cadastrar_produto({"codigo_interno": "P1", "descricao": "Arroz", "ean_gtin": "789-1"})
        with self.assertRaises(CadastrosError):
            cad.cadastrar_produto({"codigo_interno": "P1", "descricao": "Outro"})
        with self.assertRaises(CadastrosError):
            cad.cadastrar_produto({"codigo_interno": "P2", "descricao": "Outro", "ean_gtin": "7891"})
        with self.assertRaises(CadastrosError):
            cad.cadastrar_produto({"codigo_interno": "P3", "descricao": "Outro", "preco_venda": "abc"})
        with self.assertRaises(CadastrosError):
            cad.cadastrar_produto({"codigo_interno": "P4", "descricao": "Outro", "preco_venda": float("nan")})

    def test_conta_pagar_limites_e_valores_invalidos(self):
        fin = FinanceiroService(self.db)
        with self.assertRaises(FinanceiroError):
            fin.criar_conta_pagar("Forn", 100, "2026-12-01", 100000)
        with self.assertRaises(FinanceiroError):
            fin.criar_conta_pagar("Forn", float("inf"), "2026-12-01")
        with self.assertRaises(FinanceiroError):
            fin.criar_conta_pagar("Forn", float("nan"), "2026-12-01")
        with self.assertRaises(FinanceiroError):
            fin.criar_conta_pagar("Forn", "abc", "2026-12-01")
        with self.assertRaises(FinanceiroError):
            fin.criar_conta_pagar("Forn", 100, "2026-12-01", "abc")
        parcelas = fin.criar_conta_pagar("Forn", 100, "2026-12-01", 3)
        self.assertEqual(sum(p["valor_original"] for p in parcelas), 100.0)


class TestAuditoriaDevolucaoEstorno(BaseComBanco):
    def _produto(self):
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.db.atomic_tx() as conn:
            conn.execute(
                "INSERT INTO produtos (codigo_interno, descricao, unidade, preco_custo, preco_venda, estoque_atual, atualizado_em)"
                " VALUES ('P01', 'Feijao', 'KG', 5.0, 8.0, 20.0, ?)",
                (agora,),
            )

    def test_devolucao_recusa_nan_e_infinito_sem_alterar_estoque(self):
        self._produto()
        aud = ServicoAuditoriaCorrecoes(self.db)
        for qtd in (float("nan"), float("inf")):
            with self.assertRaises(AuditoriaErro):
                aud.processar_devolucao_completa(
                    self.admin["id"], [{"produto_id": 1, "quantidade": qtd}], "TROCA_DIRETA", "teste", pin_gerente="9999"
                )
        with self.assertRaises(AuditoriaErro):
            aud.processar_devolucao_completa(
                self.admin["id"], [{"produto_id": 1, "quantidade": 1, "preco_unitario": float("nan")}],
                "TROCA_DIRETA", "teste", pin_gerente="9999",
            )
        with self.assertRaises(AuditoriaErro):
            aud.processar_devolucao_completa(
                self.admin["id"], [{"quantidade": 1}], "TROCA_DIRETA", "teste", pin_gerente="9999"
            )
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT estoque_atual FROM produtos WHERE id = 1").fetchone()[0], 20.0)

    def test_estorno_sem_usuario_registra_o_gerente_autorizador(self):
        self._produto()
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.db.atomic_tx() as conn:
            conn.execute(
                "INSERT INTO caixas_sessoes (terminal_id, operador_id, aberto_em) VALUES ('CAIXA-01', ?, ?)",
                (self.admin["id"], agora),
            )
            conn.execute(
                "INSERT INTO vendas (terminal_id, operador_id, total_liquido, criado_em) VALUES ('CAIXA-01', ?, 10, ?)",
                (self.admin["id"], agora),
            )
            conn.execute("INSERT INTO venda_pagamentos (venda_id, forma_pagamento, valor) VALUES (1, 'DINHEIRO', 10)")
        aud = ServicoAuditoriaCorrecoes(self.db)
        aud.estornar_pagamento(1, pin_gerente="1111", motivo="teste", sessao_caixa_id=1)
        with self.db.connect() as conn:
            mov = conn.execute("SELECT usuario_id FROM caixas_movimentos WHERE sessao_id = 1").fetchone()
        self.assertEqual(mov["usuario_id"], self.ger["id"])


class TestServidorLan(BaseComBanco):
    def setUp(self):
        super().setUp()
        from servidor_lan.app import criar_app_servidor

        self.app = criar_app_servidor(db_path=self.db_path, schema_path=SCHEMA)
        self.client = self.app.test_client()
        # Desde a 1.1.0 toda rota /api exige login: entra como o ADMIN criado no setUp.
        r = self.client.post("/api/login", json={"login": "admin", "senha": "123"})
        self.client.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + r.get_json()["token"]

    def test_corpo_invalido_ou_nao_objeto_responde_400_json(self):
        r = self.client.post("/api/produtos", data="[1, 2]", content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("erro", r.get_json())
        r = self.client.post("/api/produtos", data="{isso nao e json", content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("erro", r.get_json())

    def test_campo_ausente_e_numero_invalido_respondem_400(self):
        r = self.client.post("/api/estoque/devolucao", json={"itens": [{"produto_id": 1, "quantidade": 1}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("erro", r.get_json())
        r = self.client.post("/api/financeiro/pagar", json={
            "fornecedor_nome": "F", "valor_total": "abc", "data_vencimento_base": "2026-12-01"})
        self.assertEqual(r.status_code, 400)

    def test_produto_duplicado_responde_400_e_nao_500(self):
        ok = self.client.post("/api/produtos", json={"codigo_interno": "P1", "descricao": "Arroz"})
        self.assertEqual(ok.status_code, 201)
        dup = self.client.post("/api/produtos", json={"codigo_interno": "P1", "descricao": "Arroz"})
        self.assertEqual(dup.status_code, 400)

    def test_rota_inexistente_responde_json(self):
        r = self.client.get("/api/nao-existe")
        self.assertEqual(r.status_code, 404)
        self.assertIn("erro", r.get_json())

    def test_status_nao_expoe_caminho_do_banco(self):
        r = self.client.get("/api/status")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("banco", r.get_json())

    def test_backup_com_destino_fora_da_pasta_e_recusado(self):
        alvo = str(Path(self.tmp.name) / "fora" / "x.sqlite")
        r = self.client.post("/api/config/backup", json={"destino_arquivo": alvo})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Path(alvo).exists())

    def test_pasta_de_dados_respeita_variavel_de_ambiente(self):
        from servidor_lan.app import obter_pasta_dados_servidor

        destino = Path(self.tmp.name) / "dados_custom"
        antigo = os.environ.get("SI_MERCADOS_DATA_DIR")
        os.environ["SI_MERCADOS_DATA_DIR"] = str(destino)
        try:
            self.assertEqual(obter_pasta_dados_servidor(), destino)
            self.assertTrue(destino.is_dir())
        finally:
            if antigo is None:
                os.environ.pop("SI_MERCADOS_DATA_DIR", None)
            else:
                os.environ["SI_MERCADOS_DATA_DIR"] = antigo


class _ServidorFalso:
    """Servidor HTTP local que responde com códigos programados, na ordem."""

    def __init__(self, codigos):
        self.codigos = list(codigos)
        self.recebidos = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                corpo = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.recebidos.append(json.loads(corpo))
                codigo = outer.codigos.pop(0) if outer.codigos else 201
                self.send_response(codigo)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"venda_id": 1, "erro": "x"}).encode())

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def parar(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class TestClientePdv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        from cliente_pdv.pdv_app import FilaOfflineLocal

        self.fila = FilaOfflineLocal(str(Path(self.tmp.name) / "fila.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_venda_recusada_nao_trava_a_fila_e_vai_para_rejeitadas(self):
        srv = _ServidorFalso([400, 201])
        try:
            self.fila.enfileirar("A", {"uuid_local": "A", "itens": []})
            self.fila.enfileirar("B", {"uuid_local": "B", "itens": [1]})
            enviados = self.fila.sincronizar(srv.url)
        finally:
            srv.parar()
        self.assertEqual(enviados, 1)
        self.assertEqual(self.fila.pendentes(), [])
        self.assertEqual(self.fila.total_rejeitadas(), 1)
        self.assertEqual(self.fila.rejeitadas()[0]["motivo"], "x")

    def test_falha_temporaria_mantem_a_venda_na_fila_em_ordem(self):
        srv = _ServidorFalso([503])
        try:
            self.fila.enfileirar("A", {"uuid_local": "A"})
            self.fila.enfileirar("B", {"uuid_local": "B"})
            enviados = self.fila.sincronizar(srv.url)
        finally:
            srv.parar()
        self.assertEqual(enviados, 0)
        self.assertEqual([u for u, _ in self.fila.pendentes()], ["A", "B"])
        self.assertEqual(self.fila.total_rejeitadas(), 0)

    def test_pdv_status_e_fila_nao_enfileiram_vendas_falsas(self):
        from cliente_pdv import pdv_app

        antigo = os.environ.get("HOME")
        os.environ["HOME"] = self.tmp.name
        try:
            app = pdv_app.criar_cliente_pdv(iniciar_sync=False)
        finally:
            if antigo is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = antigo
        c = app.test_client()
        c.get("/")
        r = c.get("/api/pdv/status")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["servidor_online"])
        self.assertEqual(c.get("/api/pdv/fila").get_json()["pendentes_fila"], 0)
        r = c.post("/api/pdv/finalizar", data="[1]", content_type="application/json")
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()

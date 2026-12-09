"""Identidade visual (manual): cores, telas, segurança das páginas, consulta de produto, painel e PDV no navegador."""
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from database.db_manager import DatabaseManager
from modules.caixa.service import CaixaService
from modules.configuracoes.service import ConfiguracoesService
from servidor_lan.app import criar_app_servidor

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = str(ROOT / "database" / "schema.sql")
CSS = (ROOT / "static" / "css" / "identidade.css").read_text(encoding="utf-8")
FMT = "%Y-%m-%d %H:%M:%S"


def luminancia(hex_cor: str) -> float:
    h = hex_cor.lstrip("#")
    canais = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255
        canais.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * canais[0] + 0.7152 * canais[1] + 0.0722 * canais[2]


def contraste(a: str, b: str) -> float:
    la, lb = sorted((luminancia(a), luminancia(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def variavel(nome: str) -> str:
    m = re.search(rf"--{nome}:\s*(#[0-9A-Fa-f]{{6}})", CSS)
    assert m, f"variável --{nome} não encontrada no CSS"
    return m.group(1).upper()


class TestPaletaDoManual(unittest.TestCase):
    def test_cores_oficiais_iguais_ao_manual(self):
        esperado = {
            "azul-marinho": "#1E3A8A", "verde-esmeralda": "#008767", "verde-menta": "#34D399",
            "verde-suave": "#A7F3D0", "branco-gelo": "#F9FAFB", "noite": "#0F172A", "grafite": "#1E293B",
        }
        for nome, hexa in esperado.items():
            self.assertEqual(variavel(nome), hexa, nome)

    def test_regras_de_contraste_do_manual(self):
        branco = "#FFFFFF"
        casos = [  # (texto, fundo, mínimo WCAG para texto normal)
            (branco, variavel("verde-esmeralda"), 4.5),   # cabeçalho/botões do PDV
            (branco, variavel("azul-marinho"), 4.5),      # cabeçalho/barra lateral do ERP
            (variavel("noite"), variavel("verde-suave"), 4.5),   # linha ativa: texto escuro obrigatório
            (variavel("noite"), variavel("verde-menta"), 4.5),   # botão F10
            (variavel("verde-menta"), variavel("noite"), 4.5),   # visor do total
            (variavel("grafite"), variavel("branco-gelo"), 4.5), # texto padrão
            (variavel("verde-esmeralda"), branco, 4.5),   # etiqueta MERCADOS sobre branco (logotipo é isento do WCAG, mas passa)
            (variavel("verde-texto"), variavel("branco-gelo"), 4.5),  # mensagens de sucesso sobre o fundo das telas
            (variavel("verde-texto"), branco, 4.5),
            (variavel("verde-menta"), variavel("azul-marinho"), 4.5),     # MERCADOS sobre barra azul
            ("#CBD5E1", variavel("azul-marinho"), 4.5),   # textos secundários na barra azul
            (variavel("texto-suave"), variavel("branco-gelo"), 4.5),
            (variavel("erro"), branco, 4.5),
        ]
        for texto, fundo, minimo in casos:
            self.assertGreaterEqual(contraste(texto, fundo), minimo, f"{texto} sobre {fundo}")


class TestModelosHtml(unittest.TestCase):
    def test_sem_script_ou_estilo_inline_compativel_com_csp(self):
        for arq in (ROOT / "templates").glob("*.html"):
            html = arq.read_text(encoding="utf-8")
            self.assertNotRegex(html, r"<script(?![^>]*\ssrc=)[^>]*>", f"{arq.name}: script inline")
            self.assertNotRegex(html, r"<style", f"{arq.name}: <style> inline")
            self.assertNotRegex(html, r"\sstyle=", f"{arq.name}: atributo style")
            self.assertNotRegex(html, r"\son[a-z]+=", f"{arq.name}: manipulador inline (onclick...)")
            self.assertNotRegex(html, r"https?://", f"{arq.name}: recurso externo")

    def test_javascript_e_css_sem_recurso_externo(self):
        for arq in list((ROOT / "static" / "js").glob("*.js")) + [ROOT / "static" / "css" / "identidade.css"]:
            self.assertNotRegex(arq.read_text(encoding="utf-8"), r"https?://", arq.name)

    def test_nucleo_js_passa_nos_testes_do_node(self):
        if not shutil.which("node"):
            self.skipTest("node não instalado")
        r = subprocess.run(["node", str(ROOT / "tests" / "js" / "test_nucleo.js")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_javascript_tem_sintaxe_valida(self):
        if not shutil.which("node"):
            self.skipTest("node não instalado")
        for arq in (ROOT / "static" / "js").glob("*.js"):
            r = subprocess.run(["node", "--check", str(arq)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{arq.name}: {r.stderr}")

    def test_versao_do_codigo_igual_a_do_pacote(self):
        from core.versao import VERSAO
        script = (ROOT / "scripts" / "build_deb.sh").read_text(encoding="utf-8")
        self.assertIn(f'PKG_VERSION="{VERSAO}"', script)


class BaseServidor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "t.db")
        self.app = criar_app_servidor(db_path=self.db_path, schema_path=SCHEMA)
        self.db = DatabaseManager(self.db_path, SCHEMA)
        cfg = ConfiguracoesService(self.db, pasta_backups=str(Path(self.tmp.name) / "bk"))
        cfg.criar_usuario_admin({"nome": "Admin", "login": "admin", "senha": "senha-admin", "perfil": "ADMIN", "pin_gerente": "9999"})
        cfg.criar_usuario_admin({"nome": "Caixa", "login": "caixa", "senha": "senha-caixa", "perfil": "OPERADOR"}, pin_admin="9999")
        cfg.criar_usuario_admin({"nome": "Gerente", "login": "ger", "senha": "senha-ger", "perfil": "GERENTE", "pin_gerente": "1111"}, pin_admin="9999")
        self.cfg = cfg

    def tearDown(self):
        self.tmp.cleanup()

    def abrir_sessao_caixa(self, login="caixa", terminal="CAIXA-01"):
        with self.db.connect() as conn:
            operador_id = int(conn.execute("SELECT id FROM usuarios WHERE login=?", (login,)).fetchone()[0])
        return CaixaService(self.db).abrir(terminal, operador_id, 0)["sessao_caixa_id"]

    def produto(self, codigo, descricao, preco, ean=None, unidade="UN", estoque=10.0, minimo=0.0, fracionado=0, ativo=1):
        agora = datetime.now().strftime(FMT)
        with self.db.atomic_tx() as conn:
            conn.execute(
                "INSERT INTO produtos (codigo_interno, ean_gtin, descricao, unidade, preco_custo, preco_venda, estoque_atual,"
                " estoque_minimo, permite_fracionado, ativo, atualizado_em) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (codigo, ean, descricao, unidade, preco / 2, preco, estoque, minimo, fracionado, ativo, agora))

    def cliente(self, login=None, senha=None):
        c = self.app.test_client()
        if login:
            tok = c.post("/api/login", json={"login": login, "senha": senha}).get_json()["token"]
            c.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + tok
        return c


class TestPaginas(BaseServidor):
    def test_paginas_publicas_com_a_marca(self):
        c = self.app.test_client()
        for url, trecho in [("/login", "Acesso ao sistema"), ("/erp", "Área de Trabalho"), ("/pdv", "PDV Frente de Loja")]:
            r = c.get(url)
            self.assertEqual(r.status_code, 200, url)
            html = r.get_data(as_text=True)
            self.assertIn(trecho, html)
            self.assertIn("Sistema Integrado", html)
            self.assertIn("Mercados", html)
            self.assertIn("/static/css/identidade.css", html)
            self.assertIn("logo-icone.svg", html)

    def test_slogan_aparece_no_login_e_no_erp(self):
        c = self.app.test_client()
        for url in ("/login", "/erp"):
            self.assertIn("Gestão Completa para Seu Supermercado", c.get(url).get_data(as_text=True))

    def test_raiz_redireciona_para_a_area_de_trabalho(self):
        r = self.app.test_client().get("/")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/erp"))

    def test_cabecalhos_de_seguranca_nas_paginas(self):
        r = self.app.test_client().get("/pdv")
        csp = r.headers["Content-Security-Policy"]
        self.assertIn("script-src 'self'", csp)
        self.assertIn("default-src 'none'", csp)
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")

    def test_arquivos_estaticos_servidos(self):
        c = self.app.test_client()
        for url in ["/static/css/identidade.css", "/static/img/logo-icone.svg", "/static/js/nucleo.js",
                    "/static/js/comum.js", "/static/js/pdv.js", "/static/js/erp.js", "/static/js/login.js"]:
            resposta = c.get(url)
            try:
                self.assertEqual(resposta.status_code, 200, url)
            finally:
                resposta.close()

    def test_terminal_da_url_e_sanitizado(self):
        c = self.app.test_client()
        html = c.get('/pdv?terminal=CAIXA-07').get_data(as_text=True)
        self.assertIn('data-terminal="CAIXA-07"', html)
        html = c.get('/pdv?terminal="><script>alert(1)</script>').get_data(as_text=True)
        self.assertNotIn("<script>alert", html)
        self.assertIn('data-terminal="CAIXA-01"', html)

    def test_status_informa_versao(self):
        from core.versao import VERSAO
        self.assertEqual(self.app.test_client().get("/api/status").get_json()["versao"], VERSAO)

    def test_endpoint_pdv_registra_venda_e_baixa_estoque(self):
        self.produto("ARROZ-HTTP", "Arroz", 10.0, estoque=5)
        with self.db.connect() as conn:
            produto_id = conn.execute(
                "SELECT id FROM produtos WHERE codigo_interno='ARROZ-HTTP'"
            ).fetchone()[0]
        cliente = self.cliente("caixa", "senha-caixa")
        payload = {
            "uuid_local": "72345678-1234-4234-9234-123456789abc",
            "terminal_id": "CAIXA-01",
            "sessao_caixa_id": self.abrir_sessao_caixa(),
            "itens": [{"produto_id": produto_id, "quantidade": 1}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 10.0}],
            "troco": 0,
        }
        resposta = cliente.post("/api/pdv/finalizar", json=payload)
        self.assertEqual(resposta.status_code, 201, resposta.get_json())
        venda_id = resposta.get_json()["venda_id"]
        with self.db.connect() as conn:
            venda = conn.execute("SELECT total_liquido,status FROM vendas WHERE id=?", (venda_id,)).fetchone()
            saldo = conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (produto_id,)).fetchone()[0]
            movimentos = conn.execute(
                "SELECT COUNT(*) FROM estoque_kardex WHERE referencia_tipo='VENDA' AND referencia_id=?",
                (venda_id,),
            ).fetchone()[0]
        self.assertEqual(venda["total_liquido"], 10.0)
        self.assertEqual(venda["status"], "FINALIZADA")
        self.assertEqual(saldo, 4.0)
        self.assertEqual(movimentos, 1)

    def test_falha_kardex_reverte_venda_e_nao_expoe_erro_sql(self):
        self.produto("ARROZ-ROLLBACK", "Arroz", 10.0, estoque=5)
        with self.db.atomic_tx() as conn:
            produto_id = conn.execute(
                "SELECT id FROM produtos WHERE codigo_interno='ARROZ-ROLLBACK'"
            ).fetchone()[0]
            conn.execute(
                """CREATE TRIGGER falhar_kardex_venda BEFORE INSERT ON estoque_kardex
                   WHEN NEW.referencia_tipo='VENDA'
                   BEGIN SELECT RAISE(ABORT, 'detalhe interno simulado'); END"""
            )
        cliente = self.cliente("caixa", "senha-caixa")
        payload = {
            "uuid_local": "82345678-1234-4234-9234-123456789abc",
            "terminal_id": "CAIXA-01",
            "sessao_caixa_id": self.abrir_sessao_caixa(),
            "itens": [{"produto_id": produto_id, "quantidade": 1}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 10.0}],
            "troco": 0,
        }
        resposta = cliente.post("/api/pdv/finalizar", json=payload)
        self.assertEqual(resposta.status_code, 500)
        self.assertEqual(resposta.get_json(), {"erro": "Falha interna ao registrar a venda."})
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM vendas").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM venda_itens").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM venda_pagamentos").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM estoque_kardex").fetchone()[0], 0)
            self.assertEqual(
                conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (produto_id,)).fetchone()[0], 5.0
            )

    def test_cliente_pdv_enfileira_offline_e_sincroniza_uma_vez_ao_reconectar(self):
        from cliente_pdv import pdv_app
        from werkzeug.serving import make_server

        self.produto("ARROZ-RECONEXAO", "Arroz", 10.0, estoque=5)
        with self.db.connect() as conn:
            produto_id = conn.execute(
                "SELECT id FROM produtos WHERE codigo_interno='ARROZ-RECONEXAO'"
            ).fetchone()[0]

        home = Path(self.tmp.name) / "pdv-home"
        home.mkdir()
        home_original = os.environ.get("HOME")
        try:
            os.environ["HOME"] = str(home)
            pasta_pdv = pdv_app.obter_pasta_pdv()
            (pasta_pdv / "config_pdv.json").write_text(json.dumps({
                "servidor_lan_url": "http://127.0.0.1:9",
                "terminal_id": "CAIXA-01",
                "usuario_terminal": "caixa",
                "senha_terminal": "senha-caixa",
            }), encoding="utf-8")
            cliente_local = pdv_app.criar_cliente_pdv(iniciar_sync=False).test_client()
            cliente_local.get("/")
        finally:
            if home_original is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = home_original

        payload = {
            "uuid_local": "92345678-1234-4234-9234-123456789abc",
            "terminal_id": "CAIXA-01",
            "sessao_caixa_id": self.abrir_sessao_caixa(),
            "itens": [{"produto_id": produto_id, "quantidade": 1}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 10.0}],
            "troco": 0,
        }
        resposta_offline = cliente_local.post("/api/pdv/finalizar", json=payload)
        self.assertEqual(resposta_offline.status_code, 202)
        caminho_fila = pasta_pdv / "fila_pdv.db"
        fila = pdv_app.FilaOfflineLocal(str(caminho_fila))
        self.assertEqual(len(fila.pendentes()), 1)

        servidor = make_server("127.0.0.1", 0, self.app)
        thread = threading.Thread(target=servidor.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{servidor.server_port}"
            sessao = pdv_app.SessaoServidor(url, "caixa", "senha-caixa", "CAIXA-01")
            self.assertEqual(fila.sincronizar(url, sessao=sessao), 1)
            self.assertEqual(fila.pendentes(), [])
            # Simula o terminal reenviando o mesmo UUID após perder a confirmação local do primeiro envio.
            fila.enfileirar(payload["uuid_local"], payload)
            self.assertEqual(fila.sincronizar(url, sessao=sessao), 1)
            self.assertEqual(fila.pendentes(), [])
            with self.db.connect() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM vendas").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM venda_itens").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM venda_pagamentos").fetchone()[0], 1)
                self.assertEqual(
                    conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (produto_id,)).fetchone()[0], 4.0
                )
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM estoque_kardex").fetchone()[0], 1)
        finally:
            servidor.shutdown()
            thread.join(timeout=3)
            servidor.server_close()

    def test_worker_pdv_recupera_fila_apos_reiniciar_e_sincroniza_automaticamente(self):
        from cliente_pdv import pdv_app
        from werkzeug.serving import make_server

        self.produto("ARROZ-WORKER", "Arroz", 10.0, estoque=5)
        with self.db.connect() as conn:
            produto_id = conn.execute(
                "SELECT id FROM produtos WHERE codigo_interno='ARROZ-WORKER'"
            ).fetchone()[0]

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sonda:
            sonda.bind(("127.0.0.1", 0))
            porta = sonda.getsockname()[1]
        url = f"http://127.0.0.1:{porta}"
        home = Path(self.tmp.name) / "pdv-worker-home"
        home.mkdir()
        home_original = os.environ.get("HOME")
        servidor = None
        thread_servidor = None
        app_inicial = None
        app_cliente = None
        try:
            os.environ["HOME"] = str(home)
            pasta_pdv = pdv_app.obter_pasta_pdv()
            (pasta_pdv / "config_pdv.json").write_text(json.dumps({
                "servidor_lan_url": url,
                "terminal_id": "CAIXA-01",
                "usuario_terminal": "caixa",
                "senha_terminal": "senha-caixa",
            }), encoding="utf-8")
            app_inicial = pdv_app.criar_cliente_pdv(iniciar_sync=False)
            cliente = app_inicial.test_client()
            cliente.get("/")
            payload = {
                "uuid_local": "a2345678-1234-4234-9234-123456789abc",
                "terminal_id": "CAIXA-01",
                "sessao_caixa_id": self.abrir_sessao_caixa(),
                "itens": [{"produto_id": produto_id, "quantidade": 1}],
                "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 10.0}],
                "troco": 0,
            }
            resposta = cliente.post("/api/pdv/finalizar", json=payload)
            self.assertEqual(resposta.status_code, 202)
            fila = pdv_app.FilaOfflineLocal(str(pasta_pdv / "fila_pdv.db"))
            self.assertEqual(len(fila.pendentes()), 1)

            servidor = make_server("127.0.0.1", porta, self.app)
            thread_servidor = threading.Thread(target=servidor.serve_forever, daemon=True)
            thread_servidor.start()
            # Simula reiniciar o app: uma instância nova reabre o mesmo SQLite local já com a venda pendente.
            del cliente
            app_inicial = None
            app_cliente = pdv_app.criar_cliente_pdv(iniciar_sync=True, intervalo_sync_seg=0.05)
            prazo = time.monotonic() + 8
            while fila.pendentes() and time.monotonic() < prazo:
                time.sleep(0.02)
            self.assertEqual(fila.pendentes(), [], "o worker não sincronizou a venda após a reconexão")
            app_cliente.extensions["pdv_sync_stop_event"].set()
            app_cliente.extensions["pdv_sync_thread"].join(timeout=3)
            self.assertFalse(app_cliente.extensions["pdv_sync_thread"].is_alive())

            with self.db.connect() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM vendas").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM venda_pagamentos").fetchone()[0], 1)
                self.assertEqual(
                    conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (produto_id,)).fetchone()[0], 4.0
                )
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM estoque_kardex").fetchone()[0], 1)
        finally:
            if app_cliente is not None and app_cliente.extensions["pdv_sync_thread"] is not None:
                app_cliente.extensions["pdv_sync_stop_event"].set()
                app_cliente.extensions["pdv_sync_thread"].join(timeout=3)
            if servidor is not None:
                servidor.shutdown()
            if thread_servidor is not None:
                thread_servidor.join(timeout=3)
            if servidor is not None:
                servidor.server_close()
            if home_original is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = home_original


class TestConsultaProduto(BaseServidor):
    def setUp(self):
        super().setUp()
        self.produto("ARROZ5", "Arroz Branco Tipo 1 5kg", 27.9, ean="7891000100103", estoque=40)
        self.produto("001000", "Pão Francês", 30.0, unidade="KG", fracionado=1)
        self.produto("INATIVO", "Produto inativo", 5.0, ean="7890000000017", ativo=0)
        self.produto("LEITE1", "Leite Integral UHT 1L", 4.5, ean="7891000300309")
        self.c = self.cliente("caixa", "senha-caixa")

    def test_exige_login_e_permissao_de_venda(self):
        self.assertEqual(self.app.test_client().get("/api/produtos/consulta?codigo=1").status_code, 401)
        # operador tem PDV_VENDA; remove a permissão e deve receber 403
        adm = self.cliente("admin", "senha-admin")
        r = adm.put("/api/config/usuarios/2/permissoes", json={"permissoes": {"PDV_VENDA": False}, "pin_admin": "9999"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.c.get("/api/produtos/consulta?codigo=7891000100103").status_code, 403)

    def test_finalizacao_exige_permissao_pdv(self):
        self.assertEqual(self.app.test_client().post("/api/pdv/finalizar", json={}).status_code, 401)
        adm = self.cliente("admin", "senha-admin")
        resposta = adm.put(
            "/api/config/usuarios/2/permissoes",
            json={"permissoes": {"PDV_VENDA": False}, "pin_admin": "9999"},
        )
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(self.c.post("/api/pdv/finalizar", json={}).status_code, 403)

    def test_busca_por_ean_codigo_interno_e_balanca(self):
        p = self.c.get("/api/produtos/consulta?codigo=7891000100103").get_json()
        self.assertEqual((p["descricao"], p["preco_venda"], p["unidade"]), ("Arroz Branco Tipo 1 5kg", 27.9, "UN"))
        self.assertEqual(self.c.get("/api/produtos/consulta?codigo=ARROZ5").get_json()["ean_gtin"], "7891000100103")
        self.assertEqual(self.c.get("/api/produtos/consulta?codigo=001000&balanca=1").get_json()["descricao"], "Pão Francês")
        self.assertEqual(self.c.get("/api/produtos/consulta?codigo=1000&balanca=1").get_json()["descricao"], "Pão Francês")
        self.assertTrue(self.c.get("/api/produtos/consulta?codigo=001000&balanca=1").get_json()["permite_fracionado"])

    def test_nao_encontrado_e_inativo_dao_404(self):
        self.assertEqual(self.c.get("/api/produtos/consulta?codigo=0000000000000").status_code, 404)
        self.assertEqual(self.c.get("/api/produtos/consulta?codigo=7890000000017").status_code, 404)
        self.assertEqual(self.c.get("/api/produtos/consulta").status_code, 404)
        self.assertEqual(self.c.get("/api/produtos/consulta?codigo=" + "9" * 40).status_code, 404)

    def test_codigo_com_aspas_ou_sql_nao_quebra(self):
        r = self.c.get("/api/produtos/consulta?codigo=' OR 1=1 --")
        self.assertEqual(r.status_code, 404)

    def test_busca_por_nome(self):
        r = self.c.get("/api/produtos/consulta?busca=leite").get_json()
        self.assertEqual([p["descricao"] for p in r["produtos"]], ["Leite Integral UHT 1L"])
        self.assertEqual(self.c.get("/api/produtos/consulta?busca=zzz").get_json()["produtos"], [])
        self.assertEqual(self.c.get("/api/produtos/consulta?busca=a").status_code, 400)       # mínimo 2 letras
        self.assertEqual(self.c.get("/api/produtos/consulta?busca=%25%25").get_json()["produtos"], [])  # '%' é texto, não curinga
        r = self.c.get("/api/produtos/consulta?busca=inativo").get_json()
        self.assertEqual(r["produtos"], [])


class TestPainel(BaseServidor):
    def test_painel_zerado_e_permissoes(self):
        adm = self.cliente("admin", "senha-admin")
        d = adm.get("/api/painel/resumo").get_json()
        self.assertEqual((d["vendas_dia_cent"], d["cupons_emitidos"], d["ticket_medio_cent"]), (0, 0, 0))
        self.assertEqual(self.cliente("caixa", "senha-caixa").get("/api/painel/resumo").status_code, 403)
        self.assertEqual(self.app.test_client().get("/api/painel/resumo").status_code, 401)
        self.assertEqual(self.cliente("ger", "senha-ger").get("/api/painel/resumo").status_code, 200)

    def test_totais_do_dia_ticket_medio_e_estoque_critico(self):
        self.produto("A", "Arroz", 10, ean="7891000100103", estoque=0, minimo=5)
        self.produto("B", "Feijão", 8, estoque=3, minimo=5)
        self.produto("C", "Açúcar", 5, estoque=50, minimo=5)
        self.produto("D", "Sal (inativo)", 2, estoque=0, minimo=5, ativo=0)
        hoje = datetime.now().strftime(FMT)
        ontem = "2000-01-01 10:00:00"
        with self.db.atomic_tx() as conn:
            for total, status, quando in [(100.0, "FINALIZADA", hoje), (50.5, "FINALIZADA", hoje),
                                          (999.0, "CANCELADA", hoje), (700.0, "FINALIZADA", ontem)]:
                conn.execute("INSERT INTO vendas (terminal_id, operador_id, total_liquido, status, criado_em) VALUES ('CAIXA-01', 1, ?, ?, ?)",
                             (total, status, quando))
        d = self.cliente("admin", "senha-admin").get("/api/painel/resumo").get_json()
        self.assertEqual(d["vendas_dia_cent"], 15050)
        self.assertEqual(d["cupons_emitidos"], 2)
        self.assertEqual(d["ticket_medio_cent"], 7525)
        self.assertEqual(d["total_estoque_critico"], 2)
        self.assertEqual([p["descricao"] for p in d["estoque_critico"]], ["Arroz", "Feijão"])  # mais crítico primeiro; inativo fora
        self.assertEqual(d["estoque_critico"][0]["ean"], "7891000100103")


class TestPermissaoRelatorios(BaseServidor):
    def test_perfis_padrao_e_coerencia_entre_eu_e_checagem(self):
        eu_adm = self.cliente("admin", "senha-admin").get("/api/eu").get_json()["permissoes"]
        eu_cx = self.cliente("caixa", "senha-caixa").get("/api/eu").get_json()["permissoes"]
        self.assertTrue(eu_adm["RELATORIOS_VER"])
        self.assertFalse(eu_cx["RELATORIOS_VER"])
        # usuário criado antes da permissão existir (sem linha gravada): GERENTE tem, OPERADOR não, e /api/eu concorda
        with self.db.atomic_tx() as conn:
            conn.execute("DELETE FROM usuarios_permissoes WHERE permissao = 'RELATORIOS_VER'")
        self.assertTrue(self.cfg.usuario_tem_permissao(3, "RELATORIOS_VER"))
        self.assertFalse(self.cfg.usuario_tem_permissao(2, "RELATORIOS_VER"))
        self.assertTrue(self.cfg.obter_usuario_com_permissoes(3)["permissoes"]["RELATORIOS_VER"])
        self.assertFalse(self.cfg.obter_usuario_com_permissoes(2)["permissoes"]["RELATORIOS_VER"])
        # GERENTE continua sem poder gerenciar usuários por padrão
        self.assertFalse(self.cfg.usuario_tem_permissao(3, "ADMIN_USUARIOS"))


class TestClientePdvModoTerminal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cabecalhos_recebidos = []
        self.senhas_recebidas = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def _resp(self, codigo, corpo):
                self.send_response(codigo)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(corpo).encode())

            def do_POST(self):
                corpo = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                try:
                    outer.senhas_recebidas.append(json.loads(corpo.decode()).get("senha"))
                except Exception:
                    pass
                self._resp(200, {"token": "TK"})

            def do_GET(self):
                outer.cabecalhos_recebidos.append(self.headers.get("Authorization"))
                if self.headers.get("Authorization") != "Bearer TK":
                    return self._resp(401, {"erro": "Autenticação necessária."})
                if "codigo=0000" in self.path:
                    return self._resp(404, {"erro": "Produto não encontrado."})
                self._resp(200, {"id": 1, "descricao": "Arroz", "preco_venda": 27.9})

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def criar_app(self, usuario="caixa", url=None, iniciar_sync=False, intervalo_sync=5.0):
        from cliente_pdv import pdv_app
        pasta = Path(self.tmp.name) / ".config" / "SistemaIntegradoPDV"
        antigo = os.environ.get("HOME")
        os.environ["HOME"] = self.tmp.name
        try:
            pasta_real = pdv_app.obter_pasta_pdv()
            (pasta_real / "config_pdv.json").write_text(json.dumps({
                "servidor_lan_url": url or self.url, "terminal_id": "CAIXA-02",
                "usuario_terminal": usuario, "senha_terminal": "segredo"}), encoding="utf-8")
            return pdv_app.criar_cliente_pdv(iniciar_sync=iniciar_sync, intervalo_sync_seg=intervalo_sync)
        finally:
            if antigo is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = antigo

    def cliente_local(self, app):
        cliente = app.test_client()
        resposta = cliente.get("/")
        self.assertEqual(resposta.status_code, 200)
        return cliente

    def test_pagina_inicial_em_modo_terminal_com_marca(self):
        r = self.criar_app().test_client().get("/")
        html = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn('data-modo="terminal"', html)
        self.assertIn('data-terminal="CAIXA-02"', html)
        self.assertIn("PDV Frente de Loja", html)
        self.assertIn("script-src 'self'", r.headers["Content-Security-Policy"])
        resposta_static = self.criar_app().test_client().get("/static/js/pdv.js")
        try:
            self.assertEqual(resposta_static.status_code, 200)
        finally:
            resposta_static.close()

    def test_cliente_local_nao_expoe_rotas_da_retaguarda_erp(self):
        app = self.criar_app()
        cliente = app.test_client()
        rotas = {regra.rule for regra in app.url_map.iter_rules()}
        self.assertTrue({"/", "/api/produtos/consulta", "/api/pdv/status", "/api/pdv/fila", "/api/pdv/finalizar"}.issubset(rotas))
        self.assertNotIn("/erp", rotas)
        self.assertNotIn("/api/painel/resumo", rotas)
        self.assertEqual(cliente.get("/erp").status_code, 404)
        self.assertEqual(cliente.get("/api/painel/resumo").status_code, 404)

    def test_fila_local_informa_pendentes_e_recusadas_ao_operador(self):
        from cliente_pdv.pdv_app import FilaOfflineLocal

        app = self.criar_app()
        caminho_fila = Path(self.tmp.name) / ".config" / "sistema-integrado-pdv" / "fila_pdv.db"
        fila = FilaOfflineLocal(str(caminho_fila))
        fila.enfileirar("PENDENTE-01", {"uuid_local": "PENDENTE-01"})
        fila.enfileirar("RECUSADA-01", {"uuid_local": "RECUSADA-01"})
        fila.rejeitar("RECUSADA-01", "HTTP 400")

        cliente = self.cliente_local(app)
        resposta = cliente.get("/api/pdv/fila")
        detalhes = cliente.get("/api/pdv/fila/recusadas")
        html = cliente.get("/").get_data(as_text=True)
        self.assertEqual(resposta.get_json(), {"pendentes_fila": 1, "rejeitadas": 1})
        self.assertEqual(detalhes.status_code, 200)
        corpo = detalhes.get_json()
        self.assertEqual(corpo["total_rejeitadas"], 1)
        self.assertEqual(corpo["recusadas"][0]["uuid_local"], "RECUSADA-01")
        self.assertEqual(corpo["recusadas"][0]["motivo"], "HTTP 400")
        self.assertNotIn("payload_json", corpo["recusadas"][0])
        self.assertIn('id="estado-fila"', html)
        self.assertIn('id="btn-recusadas"', html)
        self.assertIn('id="dlg-fila-recusadas"', html)
        self.assertIn('aria-live="polite"', html)

    def test_consulta_e_repassada_ao_servidor_com_o_token_do_terminal(self):
        c = self.cliente_local(self.criar_app())
        r = c.get("/api/produtos/consulta?codigo=7891000100103")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["descricao"], "Arroz")
        self.assertIn("Bearer TK", self.cabecalhos_recebidos)
        self.assertEqual(c.get("/api/produtos/consulta?codigo=0000").status_code, 404)

    def test_servidor_fora_do_ar_responde_503_em_json(self):
        c = self.cliente_local(self.criar_app(url="http://127.0.0.1:9"))
        r = c.get("/api/produtos/consulta?codigo=1")
        self.assertEqual(r.status_code, 503)
        self.assertIn("erro", r.get_json())

    def test_arquivos_locais_com_credenciais_e_fila_sao_privados_no_posix(self):
        if os.name == "nt":
            self.skipTest("permissões POSIX não se aplicam ao Windows")

        self.criar_app()
        pasta = Path(self.tmp.name) / ".config" / "sistema-integrado-pdv"
        config = pasta / "config_pdv.json"
        fila = pasta / "fila_pdv.db"
        self.assertEqual(stat.S_IMODE(pasta.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(fila.stat().st_mode), 0o600)

    def test_api_local_exige_sessao_cookie_e_bloqueia_origem_externa(self):
        app = self.criar_app()
        cliente = app.test_client()
        sem_sessao = cliente.get("/api/pdv/fila")
        self.assertEqual(sem_sessao.status_code, 403)
        home = cliente.get("/")
        cookie = home.headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertEqual(cliente.get("/api/pdv/fila").status_code, 200)
        externa = cliente.get("/api/pdv/fila", headers={"Origin": "http://site-malicioso.example"})
        self.assertEqual(externa.status_code, 403)

    def test_senha_de_terminal_por_ambiente_tem_precedencia_sobre_config_json(self):
        from cliente_pdv import pdv_app

        antigo = os.environ.get("PDV_SENHA_TERMINAL")
        os.environ["PDV_SENHA_TERMINAL"] = "segredo-provisionado"
        try:
            cliente = self.cliente_local(self.criar_app()).get("/api/produtos/consulta?codigo=7891000100103")
        finally:
            if antigo is None:
                os.environ.pop("PDV_SENHA_TERMINAL", None)
            else:
                os.environ["PDV_SENHA_TERMINAL"] = antigo
        self.assertEqual(cliente.status_code, 200)
        self.assertEqual(self.senhas_recebidas[-1], "segredo-provisionado")

    def test_configuracao_corrompida_falha_sem_substituir_o_arquivo(self):
        from cliente_pdv import pdv_app

        caminho_config = Path(self.tmp.name) / ".config" / "sistema-integrado-pdv" / "config_pdv.json"
        caminho_config.parent.mkdir(parents=True, exist_ok=True)
        caminho_config.write_text("{ JSON incompleto", encoding="utf-8")
        antigo = os.environ.get("HOME")
        os.environ["HOME"] = self.tmp.name
        try:
            with self.assertRaises(json.JSONDecodeError):
                pdv_app.criar_cliente_pdv(iniciar_sync=False)
        finally:
            if antigo is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = antigo
        self.assertEqual(caminho_config.read_text(encoding="utf-8"), "{ JSON incompleto")

    def test_worker_registra_falha_inesperada_e_pode_ser_encerrado(self):
        from cliente_pdv import pdv_app

        falha_ocorreu = threading.Event()

        def falhar_leitura_da_fila():
            falha_ocorreu.set()
            raise RuntimeError("falha simulada")

        with patch.object(pdv_app.FilaOfflineLocal, "pendentes", side_effect=falhar_leitura_da_fila):
            with self.assertLogs("cliente_pdv.pdv_app", level="ERROR") as registros:
                app = self.criar_app(iniciar_sync=True, intervalo_sync=0.01)
                try:
                    self.assertTrue(falha_ocorreu.wait(2))
                finally:
                    self.assertTrue(app.extensions["pdv_sync_shutdown"](timeout_seg=2))

        self.assertFalse(app.extensions["pdv_sync_thread"].is_alive())
        self.assertTrue(any("Falha inesperada no ciclo de sincronização do PDV." in msg for msg in registros.output))


def _opcoes_lancamento_chromium() -> dict[str, str]:
    executavel = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    if executavel and Path(executavel).is_file():
        return {"executable_path": executavel}
    for nome in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        executavel = shutil.which(nome)
        if executavel:
            return {"executable_path": executavel}
    return {}


def _navegador_disponivel() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(**_opcoes_lancamento_chromium())
            b.close()
        return True
    except Exception:
        return False


@unittest.skipUnless(_navegador_disponivel(), "navegador (Playwright/Chromium) indisponível")
class TestTelasNoNavegador(BaseServidor):
    """Abre as telas num Chromium de verdade e opera como o caixa."""

    def setUp(self):
        super().setUp()
        from werkzeug.serving import make_server
        self.produto("ARROZ5", "Arroz Branco Tipo 1 5kg", 27.9, ean="7891000100103", estoque=40)
        self.produto("LEITE1", "Leite Integral UHT 1L", 4.5, ean="7891000300309")
        self.produto("001000", "Pão Francês", 30.0, unidade="KG", fracionado=1)
        self.produto("CRIT1", "Farinha de Trigo 1kg", 6.0, ean="7891000500507", estoque=0, minimo=5)
        self.srv = make_server("127.0.0.1", 0, self.app, threaded=True)
        self.base = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(**_opcoes_lancamento_chromium())
        self.ctx = self.browser.new_context(viewport={"width": 1366, "height": 768}, locale="pt-BR")
        self.pagina = self.ctx.new_page()
        self.erros = []
        self.pagina.on("pageerror", lambda e: self.erros.append(str(e)))
        # Erros reais: exceções JS, violações da CSP e arquivos estáticos/páginas que falham. (404 de /api/produtos/consulta
        # é o "produto não cadastrado" normal e o 401 é o login errado: não contam.)
        self.pagina.on("console", lambda m: self.erros.append(m.text) if re.search(r"Content Security Policy|Refused to", m.text) else None)
        self.pagina.on("response", lambda r: self.erros.append(f"HTTP {r.status} {r.url}")
                       if r.status >= 400 and "/api/" not in r.url else None)

    def tearDown(self):
        self.browser.close()
        self.pw.stop()
        self.srv.shutdown()
        super().tearDown()

    def espera(self, seletor):
        from playwright.sync_api import expect
        return expect(self.pagina.locator(seletor))

    def entrar(self, login, senha, destino="/erp"):
        p = self.pagina
        p.goto(self.base + "/login?next=" + destino)
        p.fill("#login", login)
        p.fill("#senha", senha)
        p.click("#btn-entrar")
        p.wait_for_url("**" + destino)
        if destino == "/pdv":
            self.espera("#btn-abrir-caixa").to_be_visible()
            p.click("#btn-abrir-caixa")
            self.espera("#dlg-abrir-caixa").to_be_visible()
            p.click("#form-abrir-caixa button[type=submit]")
            self.espera("#estado-caixa").to_contain_text("ABERTA")

    def bipar(self, texto):
        self.pagina.fill("#leitor", texto)
        self.pagina.press("#leitor", "Enter")

    def test_login_erro_e_sucesso(self):
        p = self.pagina
        p.goto(self.base + "/login")
        p.fill("#login", "admin"); p.fill("#senha", "errada"); p.click("#btn-entrar")
        self.espera("#msg").to_contain_text("inválidos")
        self.entrar("admin", "senha-admin")
        self.espera("h1").to_contain_text("Área de Trabalho")

    def test_login_nao_redireciona_para_site_externo(self):
        p = self.pagina
        p.goto(self.base + "/login?next=https://exemplo.com/roubo")
        p.fill("#login", "admin"); p.fill("#senha", "senha-admin"); p.click("#btn-entrar")
        p.wait_for_url("**/erp")
        self.assertTrue(p.url.startswith(self.base))

    def test_erp_mostra_usuario_indicadores_e_estoque_critico(self):
        self.entrar("admin", "senha-admin")
        p = self.pagina
        self.espera("#kpi-vendas").to_have_text("R$ 0,00")
        self.espera("#kpi-cupons").to_have_text("0")
        self.espera("#usuario-nome").to_contain_text("Admin")
        self.espera("#estoque-corpo").to_contain_text("Farinha de Trigo 1kg")
        self.espera("#estoque-corpo").to_contain_text("Reposição necessária")
        self.espera("#texto-servidor").to_contain_text("online")
        self.espera("#versao").to_contain_text("v1.")
        self.assertEqual(self.erros, [])

    def test_gerente_abre_tela_de_conciliacao_e_consulta_payload_original(self):
        uuid_local = "62345678-1234-4234-9234-123456789abc"
        caixa = self.cliente("caixa", "senha-caixa")
        resposta = caixa.post("/api/pdv/finalizar", json={
            "uuid_local": uuid_local, "terminal_id": "CAIXA-01", "itens": [], "pagamentos": [], "troco": 0,
        })
        self.assertEqual(resposta.status_code, 400, resposta.get_json())
        self.entrar("ger", "senha-ger")
        self.espera("#nav-conciliacao").to_be_visible()
        self.espera("#recusas-corpo").to_contain_text(uuid_local)
        self.pagina.locator("#recusas-corpo button").click()
        self.espera("#dlg-recusa").to_be_visible()
        self.espera("#recusa-original").to_contain_text(uuid_local)
        self.assertEqual(self.erros, [])

    def test_erp_sem_permissao_de_relatorios_avisa(self):
        self.entrar("caixa", "senha-caixa")
        self.espera("#painel-aviso").to_contain_text("não tem acesso")
        self.espera("#nav-conciliacao").to_be_hidden()

    def test_erp_sem_login_vai_para_a_tela_de_login(self):
        self.pagina.goto(self.base + "/erp")
        self.pagina.wait_for_url("**/login**")

    def test_sair_encerra_a_sessao(self):
        self.entrar("admin", "senha-admin")
        self.pagina.click("#btn-sair")
        self.pagina.wait_for_url("**/login")
        self.pagina.goto(self.base + "/erp")
        self.pagina.wait_for_url("**/login**")

    def test_pdv_fluxo_do_caixa(self):
        self.entrar("caixa", "senha-caixa", "/pdv")
        p = self.pagina
        self.espera("#cupom-corpo").to_contain_text("Caixa livre")
        self.espera("#leitor").to_be_focused()                                     # foco no leitor desde a abertura

        self.bipar("7891000100103")                                                  # leitura direta: 1 unidade
        self.espera("#cupom-corpo tr.ultimo").to_be_visible()
        self.espera("#total-valor").to_have_text("R$ 27,90")

        self.bipar("3*7891000300309")                                                # multiplicador
        self.espera("#total-valor").to_have_text("R$ 41,40")

        self.bipar("2001000010500")                                                  # balança: R$ 10,50 a R$ 30/kg = 0,350 kg
        self.espera("#total-valor").to_have_text("R$ 51,90")
        self.espera("#cupom-corpo").to_contain_text("0,350 kg")
        self.espera("#volumes").to_have_text("03 itens")
        self.espera("#leitor").to_be_focused()

        self.bipar("1234567890123")                                                  # inexistente, DV inválido
        self.espera("#aviso-texto").to_contain_text("dígito verificador")
        self.bipar("0*789")
        self.espera("#aviso-texto").to_contain_text("inválida")

        p.keyboard.press("F4")                                                       # cancelar item (padrão: o último)
        self.espera("#dlg-cancelar-item").to_be_visible()
        p.click("#form-cancelar-item button[type=submit]")
        self.espera("#total-valor").to_have_text("R$ 41,40")
        self.espera("#cupom-corpo").to_contain_text("cancelado")

        p.keyboard.press("F5")                                                       # CPF
        self.espera("#dlg-cpf").to_be_visible()
        p.fill("#cpf-valor", "111.111.111-11"); p.click("#form-cpf button[type=submit]")
        self.espera("#cpf-msg").to_have_text("CPF inválido.")
        p.fill("#cpf-valor", "529.982.247-25"); p.click("#form-cpf button[type=submit]")
        self.espera("#dlg-cpf").to_be_hidden()
        self.espera("#cpf-info").to_contain_text("529.982.247-25")

        p.keyboard.press("F3")                                                       # F3: multiplicar o próximo
        self.espera("#dlg-mult").to_be_visible()
        p.fill("#mult-valor", "2"); p.click("#form-mult button[type=submit]")
        self.espera("#selo-mult").to_be_visible()
        self.bipar("7891000300309")
        self.espera("#total-valor").to_have_text("R$ 50,40")
        self.espera("#selo-mult").to_be_hidden()

        p.keyboard.press("F2")                                                       # F2: consulta sem mexer na venda
        self.espera("#dlg-consulta").to_be_visible()
        p.fill("#consulta-termo", "leite"); p.press("#consulta-termo", "Enter")
        self.espera("#consulta-lista").to_contain_text("R$ 4,50")
        p.keyboard.press("Escape")
        self.espera("#dlg-consulta").to_be_hidden()
        self.espera("#total-valor").to_have_text("R$ 50,40")
        self.espera("#leitor").to_be_focused()

        p.keyboard.press("F8")                                                       # confirmar sem perder a venda ao voltar
        self.espera("#dlg-cancelar-venda").to_be_visible()
        p.click('[data-fechar="dlg-cancelar-venda"]')
        self.espera("#dlg-cancelar-venda").to_be_hidden()
        self.espera("#total-valor").to_have_text("R$ 50,40")

        p.keyboard.press("F10")                                                      # pagamento em dinheiro com troco
        self.espera("#dlg-pagamento").to_be_visible()
        self.espera("#pg-total").to_have_text("R$ 50,40")
        p.fill("#pg-recebido", "100")
        self.espera("#pg-troco").to_have_text("R$ 49,60")
        p.fill("#pg-recebido", "10"); p.click("#pg-confirmar")
        self.espera("#pg-msg").to_contain_text("menor que o total")
        p.fill("#pg-recebido", "100"); p.click("#pg-confirmar")
        self.espera("#aviso-texto").to_contain_text("registrada")
        self.espera("#total-valor").to_have_text("R$ 0,00")
        with self.db.connect() as conn:
            venda = conn.execute("SELECT total_liquido,troco,status FROM vendas ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIsNotNone(venda)
        self.assertEqual(venda["total_liquido"], 50.4)
        self.assertEqual(venda["troco"], 49.6)
        self.assertEqual(venda["status"], "FINALIZADA")

        p.keyboard.press("Escape")
        p.keyboard.press("F8")                                                       # venda finalizada não pode ser cancelada como rascunho
        self.espera("#dlg-cancelar-venda").to_be_hidden()
        self.espera("#aviso-texto").to_contain_text("Não há venda em andamento.")
        self.espera("#total-valor").to_have_text("R$ 0,00")
        self.espera("#estado-venda").to_have_text("CAIXA LIVRE")
        self.assertEqual(self.erros, [])

    def test_pdv_f5_nao_recarrega_a_pagina(self):
        self.entrar("caixa", "senha-caixa", "/pdv")
        p = self.pagina
        self.bipar("7891000100103")
        self.espera("#cupom-corpo tr.ultimo").to_be_visible()
        p.keyboard.press("F5")
        self.espera("#dlg-cpf").to_be_visible()
        self.espera("#total-valor").to_have_text("R$ 27,90")

    def test_pdv_nome_de_produto_com_html_nao_executa(self):
        self.produto("XSS", "<img src=x onerror=window.__xss=1>Produto", 1.0, ean="7891000700703")
        self.entrar("caixa", "senha-caixa", "/pdv")
        self.bipar("7891000700703")
        self.espera("#cupom-corpo").to_contain_text("<img")     # aparece como texto
        self.assertIsNone(self.pagina.evaluate("window.__xss"))

    def test_pdv_sessao_vencida_pede_novo_login_sem_perder_a_venda(self):
        self.entrar("caixa", "senha-caixa", "/pdv")
        p = self.pagina
        self.bipar("7891000100103")
        self.espera("#cupom-corpo tr.ultimo").to_be_visible()
        with self.db.atomic_tx() as conn:
            conn.execute("DELETE FROM sessoes")                                    # derruba a sessão no servidor
        self.bipar("7891000300309")
        self.espera("#dlg-login").to_be_visible()
        p.fill("#relogin-login", "caixa"); p.fill("#relogin-senha", "senha-caixa")
        p.click("#form-relogin button[type=submit]")
        self.espera("#total-valor").to_have_text("R$ 32,40")  # 27,90 + 4,50
        self.espera("#volumes").to_have_text("02 itens")


if __name__ == "__main__":
    unittest.main()

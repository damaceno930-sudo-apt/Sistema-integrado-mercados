"""Testes de login, sessão e permissões por rota (1.1.0)."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from database.db_manager import DatabaseManager
from modules.configuracoes.service import ConfiguracoesService
from servidor_lan.app import criar_app_servidor

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = str(ROOT / "database" / "schema.sql")
FMT = "%Y-%m-%d %H:%M:%S"


class BaseApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "t.db")
        self.app = criar_app_servidor(db_path=self.db_path, schema_path=SCHEMA)
        self.db = DatabaseManager(self.db_path, SCHEMA)
        self.cfg = ConfiguracoesService(self.db, pasta_backups=str(Path(self.tmp.name) / "bk"))

    def tearDown(self):
        self.tmp.cleanup()

    def novo_cliente(self, token=None):
        c = self.app.test_client()
        if token:
            c.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + token
        return c

    def criar_usuarios(self):
        self.cfg.criar_usuario_admin(
            {"nome": "Admin", "login": "admin", "senha": "senha-admin", "perfil": "ADMIN", "pin_gerente": "9999"})
        self.cfg.criar_usuario_admin(
            {"nome": "Op", "login": "op", "senha": "senha-op", "perfil": "OPERADOR"}, pin_admin="9999")
        self.cfg.criar_usuario_admin(
            {"nome": "Ger", "login": "ger", "senha": "senha-ger", "perfil": "GERENTE", "pin_gerente": "1111"},
            pin_admin="9999")

    def login(self, login, senha, terminal=None):
        return self.app.test_client().post("/api/login", json={"login": login, "senha": senha, "terminal_id": terminal})

    def token(self, login, senha):
        return self.login(login, senha).get_json()["token"]


class TestLogin(BaseApi):
    def setUp(self):
        super().setUp()
        self.criar_usuarios()

    def test_rotas_protegidas_exigem_login(self):
        c = self.novo_cliente()
        for metodo, url in [
            ("post", "/api/produtos"), ("post", "/api/clientes"), ("get", "/api/clientes/1"),
            ("post", "/api/estoque/devolucao"), ("post", "/api/config/backup"), ("put", "/api/config/usuarios/1/permissoes"),
            ("get", "/api/eu"), ("post", "/api/logout"), ("post", "/api/config/usuarios"),
        ]:
            r = getattr(c, metodo)(url, json={})
            self.assertEqual(r.status_code, 401, f"{metodo} {url}")
            self.assertEqual(r.headers.get("WWW-Authenticate"), "Bearer")

    def test_rotas_publicas_continuam_abertas(self):
        c = self.novo_cliente()
        self.assertEqual(c.get("/api/status").status_code, 200)
        self.assertEqual(c.get("/pdv").status_code, 200)

    def test_token_invalido_e_cabecalho_estranho_sao_recusados(self):
        for cab in ["Bearer lixo", "Basic abc", "Bearer", "", "Bearer " + "x" * 500]:
            c = self.app.test_client()
            r = c.get("/api/eu", headers={"Authorization": cab})
            self.assertEqual(r.status_code, 401, cab)

    def test_login_ok_devolve_token_e_permissoes(self):
        r = self.login("op", "senha-op", "CAIXA-01")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertTrue(len(d["token"]) >= 40)
        self.assertEqual(d["usuario"]["perfil"], "OPERADOR")
        self.assertTrue(d["permissoes"]["PDV_VENDA"])
        self.assertFalse(d["permissoes"]["ESTOQUE_DEVOLUCAO"])
        eu = self.novo_cliente(d["token"]).get("/api/eu")
        self.assertEqual(eu.status_code, 200)
        self.assertEqual(eu.get_json()["login"], "op")
        self.assertNotIn("senha_hash", eu.get_json())

    def test_login_ignora_maiusculas_no_login_e_nao_guarda_o_token_em_claro(self):
        d = self.login("OP", "senha-op").get_json()
        with self.db.connect() as conn:
            tokens = [r[0] for r in conn.execute("SELECT token_hash FROM sessoes")]
        self.assertTrue(tokens)
        self.assertNotIn(d["token"], tokens)

    def test_mensagem_de_erro_nao_revela_se_o_login_existe(self):
        a = self.login("op", "errada")
        b = self.login("naoexiste", "qualquer")
        self.assertEqual(a.status_code, 401)
        self.assertEqual(b.status_code, 401)
        self.assertEqual(a.get_json(), b.get_json())

    def test_campos_vazios_e_tipos_estranhos(self):
        self.assertEqual(self.app.test_client().post("/api/login", json={}).status_code, 400)
        self.assertEqual(self.app.test_client().post("/api/login", json={"login": ["a"], "senha": {"b": 1}}).status_code, 401)

    def test_bloqueio_apos_cinco_senhas_erradas_ate_com_a_senha_certa(self):
        for _ in range(5):
            self.assertEqual(self.login("op", "errada").status_code, 401)
        r = self.login("op", "senha-op")
        self.assertEqual(r.status_code, 429)
        self.assertNotIn("token", r.get_json())
        # outro usuário não é afetado
        self.assertEqual(self.login("ger", "senha-ger").status_code, 200)

    def test_bloqueio_expira_e_sucesso_zera_o_contador(self):
        for _ in range(5):
            self.login("op", "errada")
        passado = (datetime.now() - timedelta(minutes=1)).strftime(FMT)
        with self.db.atomic_tx() as conn:
            conn.execute("UPDATE login_tentativas SET bloqueado_ate = ? WHERE login = 'op'", (passado,))
        self.assertEqual(self.login("op", "senha-op").status_code, 200)
        for _ in range(4):
            self.login("op", "errada")
        self.assertEqual(self.login("op", "senha-op").status_code, 200)  # 4 erros < limite, e o sucesso zera
        for _ in range(4):
            self.login("op", "errada")
        self.assertEqual(self.login("op", "senha-op").status_code, 200)

    def test_usuario_inativo_nao_loga_e_perde_a_sessao(self):
        tok_op = self.token("op", "senha-op")
        tok_adm = self.token("admin", "senha-admin")
        op_id = self.cfg.obter_usuario_com_permissoes(2)["id"]
        r = self.novo_cliente(tok_adm).put(
            f"/api/config/usuarios/{op_id}/permissoes", json={"ativo": False, "pin_admin": "9999"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.novo_cliente(tok_op).get("/api/eu").status_code, 401)
        self.assertEqual(self.login("op", "senha-op").status_code, 401)


class TestSessao(BaseApi):
    def setUp(self):
        super().setUp()
        self.criar_usuarios()

    def test_logout_revoga_o_token(self):
        tok = self.token("op", "senha-op")
        c = self.novo_cliente(tok)
        self.assertEqual(c.get("/api/eu").status_code, 200)
        self.assertEqual(c.post("/api/logout").status_code, 200)
        self.assertEqual(c.get("/api/eu").status_code, 401)

    def test_sessao_expira_pelo_limite_total_e_pela_ociosidade(self):
        tok = self.token("op", "senha-op")
        c = self.novo_cliente(tok)
        passado = (datetime.now() - timedelta(seconds=5)).strftime(FMT)
        with self.db.atomic_tx() as conn:
            conn.execute("UPDATE sessoes SET expira_em = ?", (passado,))
        self.assertEqual(c.get("/api/eu").status_code, 401)

        tok2 = self.token("op", "senha-op")
        ocioso = (datetime.now() - timedelta(hours=5)).strftime(FMT)
        with self.db.atomic_tx() as conn:
            conn.execute("UPDATE sessoes SET ultimo_uso_em = ?", (ocioso,))
        self.assertEqual(self.novo_cliente(tok2).get("/api/eu").status_code, 401)

    def test_uso_atualiza_a_ociosidade(self):
        tok = self.token("op", "senha-op")
        quase = (datetime.now() - timedelta(hours=3, minutes=59)).strftime(FMT)
        with self.db.atomic_tx() as conn:
            conn.execute("UPDATE sessoes SET ultimo_uso_em = ?", (quase,))
        c = self.novo_cliente(tok)
        self.assertEqual(c.get("/api/eu").status_code, 200)
        with self.db.connect() as conn:
            ultimo = conn.execute("SELECT ultimo_uso_em FROM sessoes").fetchone()[0]
        self.assertGreater(ultimo, quase)

    def test_trocar_senha_encerra_as_outras_sessoes_e_vale_no_proximo_login(self):
        t1 = self.token("op", "senha-op")
        t2 = self.token("op", "senha-op")
        c1 = self.novo_cliente(t1)
        r = c1.post("/api/minha-senha", json={"senha_atual": "senha-op", "nova_senha": "nova-senha-9"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["sessoes_encerradas"], 1)
        self.assertEqual(c1.get("/api/eu").status_code, 200)          # a atual continua
        self.assertEqual(self.novo_cliente(t2).get("/api/eu").status_code, 401)
        self.assertEqual(self.login("op", "senha-op").status_code, 401)
        self.assertEqual(self.login("op", "nova-senha-9").status_code, 200)

    def test_trocar_senha_valida_a_atual_e_o_tamanho(self):
        c = self.novo_cliente(self.token("op", "senha-op"))
        self.assertEqual(c.post("/api/minha-senha", json={"senha_atual": "errada", "nova_senha": "abcdef12"}).status_code, 403)
        self.assertEqual(c.post("/api/minha-senha", json={"senha_atual": "senha-op", "nova_senha": "123"}).status_code, 400)
        self.assertEqual(c.post("/api/minha-senha", json={"senha_atual": "senha-op", "nova_senha": "senha-op"}).status_code, 400)


class TestPermissoesPorRota(BaseApi):
    def setUp(self):
        super().setUp()
        self.criar_usuarios()
        self.tok_adm = self.token("admin", "senha-admin")
        self.tok_op = self.token("op", "senha-op")
        self.tok_ger = self.token("ger", "senha-ger")

    def test_operador_sem_permissao_recebe_403(self):
        c = self.novo_cliente(self.tok_op)
        casos = [
            ("post", "/api/produtos", {"codigo_interno": "P", "descricao": "x"}),
            ("post", "/api/clientes", {"nome": "x"}),
            ("post", "/api/estoque/devolucao", {}),
            ("post", "/api/pagamentos/estornar", {}),
            ("post", "/api/financeiro/pagar", {}),
            ("post", "/api/config/backup", {}),
            ("post", "/api/config/exportar-csv", {"tabela": "clientes"}),
            ("post", "/api/config/usuarios", {}),
            ("put", "/api/config/usuarios/1/permissoes", {}),
        ]
        for metodo, url, corpo in casos:
            r = getattr(c, metodo)(url, json=corpo)
            self.assertEqual(r.status_code, 403, f"{metodo} {url}")

    def test_operador_com_permissao_de_venda_nao_recebe_aprovacao_simulada(self):
        c = self.novo_cliente(self.tok_op)
        r = c.post("/api/pagamentos/autorizar", json={"forma_pagamento": "PIX", "valor": 10})
        self.assertEqual(r.status_code, 501)
        self.assertEqual(r.get_json()["status_transacao"], "NAO_CONFIGURADO")
        self.assertNotIn("nsu_autorizacao", r.get_json())
        self.assertEqual(c.get("/api/clientes/999").status_code, 404)  # logado basta; o cliente é que não existe

    def test_permissao_concedida_depois_vale_na_hora(self):
        c = self.novo_cliente(self.tok_op)
        self.assertEqual(c.post("/api/produtos", json={"codigo_interno": "P", "descricao": "x"}).status_code, 403)
        r = self.novo_cliente(self.tok_adm).put(
            "/api/config/usuarios/2/permissoes", json={"permissoes": {"CADASTROS_GERAIS": True}, "pin_admin": "9999"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(c.post("/api/produtos", json={"codigo_interno": "P", "descricao": "x"}).status_code, 201)

    def test_gerente_sem_admin_usuarios_nao_cria_usuario_mas_com_admin_cria(self):
        corpo = {"nome": "N", "login": "n", "senha": "abcdef", "perfil": "OPERADOR", "pin_admin": "1111"}
        self.assertEqual(self.novo_cliente(self.tok_ger).post("/api/config/usuarios", json=corpo).status_code, 403)
        corpo["pin_admin"] = "9999"
        self.assertEqual(self.novo_cliente(self.tok_adm).post("/api/config/usuarios", json=corpo).status_code, 201)

    def test_usuario_do_corpo_e_ignorado_a_sessao_manda(self):
        agora = datetime.now().strftime(FMT)
        with self.db.atomic_tx() as conn:
            conn.execute(
                "INSERT INTO produtos (codigo_interno, descricao, unidade, preco_custo, preco_venda, estoque_atual, atualizado_em)"
                " VALUES ('P1', 'Feijao', 'KG', 5, 8, 10, ?)", (agora,))
        r = self.novo_cliente(self.tok_adm).post("/api/estoque/devolucao", json={
            "usuario_id": 3,  # tentativa de se passar pelo gerente
            "itens": [{"produto_id": 1, "quantidade": 1}], "forma_ressarcimento": "TROCA_DIRETA",
            "motivo": "teste", "pin_gerente": "9999"})
        self.assertEqual(r.status_code, 201, r.get_json())
        with self.db.connect() as conn:
            log = conn.execute("SELECT usuario_id FROM logs_auditoria WHERE acao = 'DEVOLUCAO_MERCADORIA'").fetchone()
        self.assertEqual(log["usuario_id"], 1)  # o admin logado, não o 3

    def test_rota_sem_permissao_configurada_e_negada(self):
        # app novo (o do setUp já atendeu requisições e não aceita mais rotas); a rota é criada antes do 1º pedido
        app2 = criar_app_servidor(db_path=self.db_path, schema_path=SCHEMA)

        @app2.get("/api/rota-nova-esquecida")
        def rota_nova_esquecida():
            return {"ok": True}

        c = app2.test_client()
        tok = c.post("/api/login", json={"login": "admin", "senha": "senha-admin"}).get_json()["token"]
        c.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + tok
        r = c.get("/api/rota-nova-esquecida")
        self.assertEqual(r.status_code, 403)
        self.assertIn("sem permissão configurada", r.get_json()["erro"])

    def test_resposta_da_api_nao_vai_para_cache(self):
        r = self.novo_cliente(self.tok_op).get("/api/eu")
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")


class TestPrimeiroUsuarioViaApi(BaseApi):
    def test_primeiro_admin_sem_login_e_depois_exige_login(self):
        c = self.novo_cliente()
        r = c.post("/api/config/usuarios", json={
            "nome": "A", "login": "a", "senha": "abcdef", "perfil": "ADMIN", "pin_gerente": "1234"})
        self.assertEqual(r.status_code, 201, r.get_json())
        r2 = c.post("/api/config/usuarios", json={
            "nome": "B", "login": "b", "senha": "abcdef", "perfil": "ADMIN", "pin_gerente": "1234"})
        self.assertEqual(r2.status_code, 401)

    def test_primeiro_usuario_que_nao_e_admin_com_pin_e_recusado(self):
        r = self.novo_cliente().post("/api/config/usuarios", json={
            "nome": "Op", "login": "op", "senha": "abcdef", "perfil": "OPERADOR"})
        self.assertEqual(r.status_code, 400)
        r = self.novo_cliente().get("/api/status")
        self.assertEqual(r.status_code, 200)


class TestRestauracaoESessao(BaseApi):
    def test_restaurar_backup_antigo_recria_tabelas_e_derruba_sessoes(self):
        import sqlite3
        self.criar_usuarios()
        tok = self.token("admin", "senha-admin")
        bkp = self.cfg.gerar_backup_sqlite()
        # simula backup feito pela 1.0.x: sem as tabelas de sessão
        c = sqlite3.connect(bkp["arquivo"])
        c.execute("DROP TABLE sessoes")
        c.execute("DROP TABLE login_tentativas")
        c.commit()
        c.close()
        r = self.novo_cliente(tok).post("/api/config/backup/restaurar",
                                         json={"arquivo_backup": bkp["arquivo"], "pin_admin": "9999"})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.novo_cliente(tok).get("/api/eu").status_code, 401)  # sessão antiga não vale mais
        self.assertEqual(self.login("admin", "senha-admin").status_code, 200)     # e dá para entrar de novo


if __name__ == "__main__":
    unittest.main()


class TestPdvComLogin(unittest.TestCase):
    """O PDV entra no servidor com o usuário do terminal e reenvia a fila usando o token."""

    def setUp(self):
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        self.tmp = tempfile.TemporaryDirectory()
        self.logins = 0
        self.token_valido = "T1"
        self.recebidas = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def _resp(self, codigo, corpo):
                self.send_response(codigo)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(corpo).encode())

            def do_POST(self):
                corpo = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if self.path == "/api/login":
                    if corpo.get("login") == "caixa" and corpo.get("senha") == "segredo":
                        outer.logins += 1
                        return self._resp(200, {"token": outer.token_valido})
                    return self._resp(401, {"erro": "Login ou senha inválidos."})
                if self.headers.get("Authorization") != f"Bearer {outer.token_valido}":
                    return self._resp(401, {"erro": "Autenticação necessária."})
                outer.recebidas.append(corpo)
                return self._resp(201, {"venda_id": 1})

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

        from cliente_pdv.pdv_app import FilaOfflineLocal, SessaoServidor
        self.fila = FilaOfflineLocal(str(Path(self.tmp.name) / "fila.db"))
        self.Sessao = SessaoServidor

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def test_envia_a_fila_com_o_token_do_login(self):
        self.fila.enfileirar("A", {"uuid_local": "A"})
        sessao = self.Sessao(self.url, "caixa", "segredo", "CAIXA-01")
        self.assertEqual(self.fila.sincronizar(self.url, sessao=sessao), 1)
        self.assertEqual(self.logins, 1)
        self.assertEqual(self.fila.pendentes(), [])

    def test_sem_credenciais_a_venda_fica_na_fila_e_nao_e_rejeitada(self):
        self.fila.enfileirar("A", {"uuid_local": "A"})
        sessao = self.Sessao(self.url, "", "", "CAIXA-01")
        self.assertEqual(self.fila.sincronizar(self.url, sessao=sessao), 0)
        self.assertEqual(len(self.fila.pendentes()), 1)
        self.assertEqual(self.fila.total_rejeitadas(), 0)

    def test_token_vencido_mantem_a_fila_e_o_proximo_ciclo_faz_login_de_novo(self):
        self.fila.enfileirar("A", {"uuid_local": "A"})
        sessao = self.Sessao(self.url, "caixa", "segredo", "CAIXA-01")
        sessao._token = "VENCIDO"
        self.assertEqual(self.fila.sincronizar(self.url, sessao=sessao), 0)   # 401: fica na fila
        self.assertEqual(len(self.fila.pendentes()), 1)
        self.assertEqual(self.fila.total_rejeitadas(), 0)
        self.assertEqual(self.fila.sincronizar(self.url, sessao=sessao), 1)   # novo login e envio
        self.assertEqual(self.logins, 1)

    def test_senha_errada_do_terminal_nao_perde_vendas(self):
        self.fila.enfileirar("A", {"uuid_local": "A"})
        sessao = self.Sessao(self.url, "caixa", "errada", "CAIXA-01")
        self.assertEqual(self.fila.sincronizar(self.url, sessao=sessao), 0)
        self.assertEqual(len(self.fila.pendentes()), 1)
        self.assertEqual(self.fila.total_rejeitadas(), 0)

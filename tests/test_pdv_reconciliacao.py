import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from database.db_manager import DatabaseManager
from modules.configuracoes.service import ConfiguracoesService
from modules.caixa.service import CaixaService
from servidor_lan.app import criar_app_servidor


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "database" / "schema.sql"


class TestReconciliacaoPdv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "mercado.db")
        self.db = DatabaseManager(self.db_path, str(SCHEMA))
        cfg = ConfiguracoesService(self.db, pasta_backups=str(Path(self.tmp.name) / "backups"))
        cfg.criar_usuario_admin({"nome": "Admin", "login": "admin", "senha": "senha-admin", "perfil": "ADMIN", "pin_gerente": "9999"})
        cfg.criar_usuario_admin({"nome": "Caixa", "login": "caixa", "senha": "senha-caixa", "perfil": "OPERADOR"}, pin_admin="9999")
        cfg.criar_usuario_admin({"nome": "Gerente", "login": "ger", "senha": "senha-ger", "perfil": "GERENTE", "pin_gerente": "1111"}, pin_admin="9999")
        self.cfg = cfg
        with self.db.connect() as conn:
            operador_id = int(conn.execute("SELECT id FROM usuarios WHERE login='caixa'").fetchone()[0])
        self.sessao_caixa_id = CaixaService(self.db).abrir("CAIXA-01", operador_id, 0)["sessao_caixa_id"]
        self.app = criar_app_servidor(db_path=self.db_path, schema_path=str(SCHEMA))

    def tearDown(self):
        self.tmp.cleanup()

    def cliente(self, login: str, senha: str):
        cliente = self.app.test_client()
        resposta = cliente.post("/api/login", json={"login": login, "senha": senha})
        self.assertEqual(resposta.status_code, 200, resposta.get_json())
        cliente.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + resposta.get_json()["token"]
        return cliente

    def payload_invalido(self, uuid_local="12345678-1234-4234-9234-123456789abc"):
        return {"uuid_local": uuid_local, "terminal_id": "CAIXA-01", "sessao_caixa_id": self.sessao_caixa_id,
                "itens": [], "pagamentos": [], "troco": 0}

    def registrar_recusa(self, payload=None):
        caixa = self.cliente("caixa", "senha-caixa")
        resposta = caixa.post("/api/pdv/finalizar", json=payload or self.payload_invalido())
        self.assertEqual(resposta.status_code, 400, resposta.get_json())
        return resposta

    def produto(self, preco=10.0, estoque=5.0):
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.db.atomic_tx() as conn:
            cur = conn.execute(
                """INSERT INTO produtos (codigo_interno, descricao, unidade, preco_custo, preco_venda,
                   estoque_atual, estoque_minimo, permite_fracionado, ativo, atualizado_em)
                   VALUES ('CONC-1', 'Produto conciliação', 'UN', ?, ?, ?, 0, 0, 1, ?)""",
                (preco / 2, preco, estoque, agora),
            )
            return int(cur.lastrowid)

    def test_schema_aditivo_recria_tabelas_em_banco_existente(self):
        # Simula uma instalação anterior sem tabela de versões nem estruturas de conciliação.
        legado_path = str(Path(self.tmp.name) / "banco-legado.db")
        with sqlite3.connect(legado_path) as legado:
            legado.execute("""CREATE TABLE usuarios (
                id INTEGER PRIMARY KEY, nome TEXT NOT NULL, login TEXT NOT NULL UNIQUE,
                senha_hash TEXT NOT NULL, salt TEXT NOT NULL, perfil TEXT NOT NULL,
                ativo INTEGER NOT NULL, criado_em TEXT NOT NULL)""")
            legado.execute("INSERT INTO usuarios VALUES (1,'Usuário antigo','legado','hash','salt','ADMIN',1,'2026-01-01')")
        DatabaseManager(legado_path, str(SCHEMA))
        db_atualizado = DatabaseManager(legado_path, str(SCHEMA))
        with db_atualizado.connect() as conn:
            tabelas = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            usuario = conn.execute("SELECT nome,login FROM usuarios WHERE id=1").fetchone()
            versoes = conn.execute("SELECT version,nome FROM schema_migrations").fetchall()
        self.assertTrue({"pdv_vendas_recusadas", "pdv_vendas_recusadas_correcoes", "pdv_vendas_recusadas_eventos"}.issubset(tabelas))
        self.assertEqual(tuple(usuario), ("Usuário antigo", "legado"))
        self.assertEqual(
            [(r["version"], r["nome"]) for r in versoes],
            [(1, "pdv_reconciliacao"), (2, "caixa_compras_lotes_identificadores"),
             (3, "idempotencia_recebimentos"), (4, "valor_recebido_venda"),
             (5, "financeiro_movimentos"), (6, "inventario_contagens"), (7, "cancelamento_venda"),
             (8, "devolucoes"), (9, "financeiro_criacoes")],
        )

    def test_permissao_de_conciliacao_nao_e_dada_ao_operador(self):
        caixa = self.cliente("caixa", "senha-caixa")
        gerente = self.cliente("ger", "senha-ger")
        self.assertFalse(caixa.get("/api/eu").get_json()["permissoes"]["PDV_VENDAS_CONCILIAR"])
        self.assertTrue(gerente.get("/api/eu").get_json()["permissoes"]["PDV_VENDAS_CONCILIAR"])
        self.assertEqual(caixa.get("/api/pdv/recusas").status_code, 403)

    def test_corrigir_em_versoes_e_reprocessar_uma_unica_vez(self):
        payload = self.payload_invalido()
        self.registrar_recusa(payload)
        caixa = self.cliente("caixa", "senha-caixa")
        gerente = self.cliente("ger", "senha-ger")

        # O operador pode finalizar venda, mas não pode ler o payload centralizado.
        self.assertEqual(caixa.get("/api/pdv/recusas").status_code, 403)
        lista = gerente.get("/api/pdv/recusas?status=ABERTA").get_json()
        self.assertEqual(lista["total"], 1)
        recusa_id = lista["itens"][0]["id"]

        reenvio_invalido = gerente.post(
            f"/api/pdv/recusas/{recusa_id}/reprocessar", json={"justificativa": "Primeira tentativa de conciliação."}
        )
        self.assertEqual(reenvio_invalido.status_code, 400)
        self.assertEqual(gerente.get(f"/api/pdv/recusas/{recusa_id}").get_json()["status"], "ABERTA")
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM vendas").fetchone()[0], 0)

        produto_id = self.produto()
        corrigido = {
            **payload,
            "itens": [{"produto_id": produto_id, "quantidade": 1}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 10}],
            "total": 10,
        }
        body = {"payload": corrigido, "justificativa": "Produto conferido e dados da tentativa revisados."}
        primeira = gerente.put(f"/api/pdv/recusas/{recusa_id}/correcao", json=body)
        self.assertEqual(primeira.status_code, 200, primeira.get_json())
        self.assertEqual(primeira.get_json()["versao_correcao"], 1)
        segunda = gerente.put(f"/api/pdv/recusas/{recusa_id}/correcao", json=body)
        self.assertEqual(segunda.status_code, 200, segunda.get_json())
        self.assertEqual(segunda.get_json()["versao_correcao"], 2)

        detalhe = gerente.get(f"/api/pdv/recusas/{recusa_id}").get_json()
        self.assertEqual(detalhe["payload_original"]["itens"], [])
        self.assertEqual(len(detalhe["correcoes"]), 2)
        self.assertEqual(detalhe["payload_corrigido"]["uuid_local"], payload["uuid_local"])

        reenviado = gerente.post(
            f"/api/pdv/recusas/{recusa_id}/reprocessar",
            json={"justificativa": "Correção revisada; autorizar nova validação pelo servidor."},
        )
        self.assertEqual(reenviado.status_code, 200, reenviado.get_json())
        venda_id = reenviado.get_json()["venda_id"]
        self.assertEqual(reenviado.get_json()["status"], "CONCILIADA")
        segunda_tentativa = gerente.post(
            f"/api/pdv/recusas/{recusa_id}/reprocessar", json={"justificativa": "Submissão duplicada."}
        )
        self.assertEqual(segunda_tentativa.status_code, 409)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM vendas").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT id FROM vendas WHERE uuid_local=?", (payload["uuid_local"],)).fetchone()[0], venda_id)
            self.assertEqual(conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (produto_id,)).fetchone()[0], 4.0)
        detalhe_final = gerente.get(f"/api/pdv/recusas/{recusa_id}").get_json()
        acoes = [evento["acao"] for evento in detalhe_final["eventos"]]
        self.assertIn("RECUSA_REGISTRADA", acoes)
        self.assertIn("CORRECAO_SALVA", acoes)
        self.assertIn("REENVIO_CONCILIADO", acoes)

    def test_nao_permite_trocar_uuid_e_encerramento_exige_justificativa(self):
        payload = self.payload_invalido("22345678-1234-4234-9234-123456789abc")
        self.registrar_recusa(payload)
        gerente = self.cliente("ger", "senha-ger")
        recusa_id = gerente.get("/api/pdv/recusas").get_json()["itens"][0]["id"]
        adulterado = {**payload, "uuid_local": "32345678-1234-4234-9234-123456789abc", "itens": [{"produto_id": 1, "quantidade": 1}], "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 1}]}
        r = gerente.put(f"/api/pdv/recusas/{recusa_id}/correcao", json={"payload": adulterado, "justificativa": "Tentativa"})
        self.assertEqual(r.status_code, 400)
        sem_justificativa = gerente.post(f"/api/pdv/recusas/{recusa_id}/encerrar", json={"justificativa": " "})
        self.assertEqual(sem_justificativa.status_code, 400)
        encerrada = gerente.post(
            f"/api/pdv/recusas/{recusa_id}/encerrar", json={"justificativa": "Cliente desistiu; sem venda realizada."}
        )
        self.assertEqual(encerrada.status_code, 200, encerrada.get_json())
        detalhe = gerente.get(f"/api/pdv/recusas/{recusa_id}").get_json()
        self.assertEqual(detalhe["status"], "RESOLVIDA_SEM_REENVIO")
        self.assertEqual(detalhe["payload_original"]["uuid_local"], payload["uuid_local"])

    def test_venda_aceita_depois_da_recusa_fecha_a_conciliacao_no_mesmo_fluxo(self):
        produto_id = self.produto(estoque=0)
        payload = {
            "uuid_local": "52345678-1234-4234-9234-123456789abc",
            "terminal_id": "CAIXA-01",
            "sessao_caixa_id": self.sessao_caixa_id,
            "itens": [{"produto_id": produto_id, "quantidade": 1}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 10}],
            "troco": 0,
        }
        self.registrar_recusa(payload)
        with self.db.atomic_tx() as conn:
            conn.execute("UPDATE produtos SET estoque_atual=2 WHERE id=?", (produto_id,))
        caixa = self.cliente("caixa", "senha-caixa")
        aceita = caixa.post("/api/pdv/finalizar", json=payload)
        self.assertEqual(aceita.status_code, 201, aceita.get_json())
        gerente = self.cliente("ger", "senha-ger")
        lista = gerente.get("/api/pdv/recusas?status=CONCILIADA").get_json()
        self.assertEqual(lista["total"], 1)
        self.assertEqual(lista["itens"][0]["venda_id"], aceita.get_json()["venda_id"])
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM vendas WHERE uuid_local=?", (payload["uuid_local"],)).fetchone()[0], 1)

    def test_uuid_existente_com_payload_diferente_nao_aplica_correcao_silenciosamente(self):
        produto_id = self.produto()
        uuid_local = "72345678-1234-4234-9234-123456789abc"
        payload_vendido = {
            "uuid_local": uuid_local, "terminal_id": "CAIXA-01",
            "sessao_caixa_id": self.sessao_caixa_id,
            "itens": [{"produto_id": produto_id, "quantidade": 1}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 10}], "troco": 0,
        }
        caixa = self.cliente("caixa", "senha-caixa")
        aceita = caixa.post("/api/pdv/finalizar", json=payload_vendido)
        self.assertEqual(aceita.status_code, 201, aceita.get_json())

        # Uma chamada inválida com o mesmo UUID pode ocorrer após uma resposta perdida.
        payload_recusado = self.payload_invalido(uuid_local)
        self.registrar_recusa(payload_recusado)
        gerente = self.cliente("ger", "senha-ger")
        recusa_id = gerente.get("/api/pdv/recusas").get_json()["itens"][0]["id"]
        payload_divergente = {
            **payload_recusado,
            "itens": [{"produto_id": produto_id, "quantidade": 2}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 20}],
        }
        correcao = gerente.put(
            f"/api/pdv/recusas/{recusa_id}/correcao",
            json={"payload": payload_divergente, "justificativa": "Tentativa corrigida para quantidade diferente."},
        )
        self.assertEqual(correcao.status_code, 200)
        conflito = gerente.post(
            f"/api/pdv/recusas/{recusa_id}/reprocessar", json={"justificativa": "Validar existência do UUID."}
        )
        self.assertEqual(conflito.status_code, 409)
        self.assertTrue(conflito.get_json()["divergencia_payload"])
        detalhe = gerente.get(f"/api/pdv/recusas/{recusa_id}").get_json()
        self.assertEqual(detalhe["status"], "ABERTA")
        self.assertEqual(detalhe["venda_existente"]["id"], aceita.get_json()["venda_id"])
        self.assertEqual(detalhe["venda_existente"]["itens"][0]["quantidade"], 1.0)

        # Só depois de igualar o conteúdo à venda registrada a duplicidade pode ser conciliada.
        correspondencia = {**payload_recusado, **payload_vendido}
        conciliacao = gerente.put(
            f"/api/pdv/recusas/{recusa_id}/correcao",
            json={"payload": correspondencia, "justificativa": "Conteúdo comparado com a venda já gravada."},
        )
        self.assertEqual(conciliacao.status_code, 200)
        duplicada = gerente.post(
            f"/api/pdv/recusas/{recusa_id}/reprocessar", json={"justificativa": "Confirmar vínculo idempotente."}
        )
        self.assertEqual(duplicada.status_code, 200, duplicada.get_json())
        self.assertTrue(duplicada.get_json()["duplicada"])
        self.assertEqual(duplicada.get_json()["status"], "CONCILIADA")
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM vendas WHERE uuid_local=?", (uuid_local,)).fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (produto_id,)).fetchone()[0], 4.0)

    def test_recusa_repetida_e_idempotente_e_payload_diferente_nao_sobrescreve(self):
        payload = self.payload_invalido("42345678-1234-4234-9234-123456789abc")
        self.registrar_recusa(payload)
        self.registrar_recusa(payload)
        alterado = {**payload, "itens": [{"produto_id": 1, "quantidade": 1}]}
        self.registrar_recusa(alterado)
        gerente = self.cliente("ger", "senha-ger")
        lista = gerente.get("/api/pdv/recusas?status=TODAS").get_json()
        self.assertEqual(lista["total"], 1)
        detalhe = gerente.get(f"/api/pdv/recusas/{lista['itens'][0]['id']}").get_json()
        self.assertEqual(detalhe["payload_original"]["itens"], [])
        self.assertIn("UUID_REUTILIZADO_COM_PAYLOAD_DIVERGENTE", [e["acao"] for e in detalhe["eventos"]])

    def test_finalizacao_http_devolve_409_para_uuid_com_conteudo_divergente(self):
        produto_id = self.produto(estoque=5)
        uuid_local = "92345678-1234-4234-9234-123456789abc"
        caixa = self.cliente("caixa", "senha-caixa")
        primeira = {
            "uuid_local": uuid_local, "terminal_id": "CAIXA-01",
            "sessao_caixa_id": self.sessao_caixa_id,
            "itens": [{"produto_id": produto_id, "quantidade": 1}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 10}], "troco": 0,
        }
        aceita = caixa.post("/api/pdv/finalizar", json=primeira)
        self.assertEqual(aceita.status_code, 201, aceita.get_json())
        divergente = {
            **primeira,
            "itens": [{"produto_id": produto_id, "quantidade": 2}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 20}],
        }
        conflito = caixa.post("/api/pdv/finalizar", json=divergente)
        self.assertEqual(conflito.status_code, 409, conflito.get_json())
        self.assertTrue(conflito.get_json()["conflito_uuid"])
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM vendas").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (produto_id,)).fetchone()[0], 4)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pdv_vendas_recusadas").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

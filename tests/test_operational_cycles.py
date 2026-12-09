import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from database.db_manager import DatabaseManager
from modules.caixa.service import CaixaError, CaixaService
from modules.cadastros.service import CadastrosError, CadastrosService
from modules.compras.service import ComprasError, ComprasService
from modules.pdv.service import PdvError, PdvService

SCHEMA = Path(__file__).resolve().parents[1] / "database" / "schema.sql"


class TestOperationalCycles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DatabaseManager(str(Path(self.tmp.name) / "teste.db"), str(SCHEMA))
        senha_hash, salt = self.db.hash_secret("senha")
        pin_hash, pin_salt = self.db.hash_secret("8472")
        with self.db.atomic_tx() as conn:
            conn.execute(
                """INSERT INTO usuarios(nome,login,senha_hash,salt,perfil,criado_em)
                   VALUES('Operador','operador',?,?, 'VENDEDOR','2026-12-07')""",
                (senha_hash, salt),
            )
            self.operador = int(conn.execute("SELECT id FROM usuarios WHERE login='operador'").fetchone()[0])
            conn.execute(
                """INSERT INTO usuarios(nome,login,senha_hash,salt,pin_gerente_hash,pin_gerente_salt,perfil,criado_em)
                   VALUES('Gerente','gerente',?,?,?,?, 'GERENTE','2026-12-07')""",
                (senha_hash, salt, pin_hash, pin_salt),
            )
            self.gerente = int(conn.execute("SELECT id FROM usuarios WHERE login='gerente'").fetchone()[0])
            conn.execute(
                """INSERT INTO produtos(codigo_interno,ean_gtin,descricao,unidade,preco_custo,preco_venda,
                   estoque_atual,atualizado_em,permite_fracionado) VALUES('SKU-1','7890000000011','Arroz','UN',1,10,5,?,0)""",
                ("2026-12-07",),
            )
            self.produto = int(conn.execute("SELECT id FROM produtos WHERE codigo_interno='SKU-1'").fetchone()[0])
        self.caixa = CaixaService(self.db)
        self.pdv = PdvService(self.db)
        self.compras = ComprasService(self.db)
        self.cadastros = CadastrosService(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_caixa_abertura_venda_totais_fechamento_e_retry_idempotente(self):
        aberta = self.caixa.abrir("PDV-01", self.operador, 0)
        sessao = aberta["sessao_caixa_id"]
        venda = self.pdv.finalizar_venda(self.operador, {
            "uuid_local": "a1234567-1234-4234-9234-123456789abc", "terminal_id": "PDV-01",
            "sessao_caixa_id": sessao, "itens": [{"produto_id": self.produto, "quantidade": 1}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 10}],
        })
        esperado = self.caixa.sessao_atual("PDV-01", self.operador)["totais_esperados"]
        self.assertEqual(esperado["DINHEIRO"], 10)
        fechamento = self.caixa.fechar(sessao, self.operador, {
            "DINHEIRO": 10, "PIX": 0, "DEBITO": 0, "CREDITO": 0, "VOUCHER": 0,
        })
        self.assertEqual(fechamento["status"], "FECHADA")
        self.assertEqual(fechamento["divergencias"], {})
        repetida = self.pdv.finalizar_venda(self.operador, {
            "uuid_local": "a1234567-1234-4234-9234-123456789abc", "terminal_id": "PDV-01",
            "sessao_caixa_id": sessao, "itens": [{"produto_id": self.produto, "quantidade": 1}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 10}],
        })
        self.assertTrue(repetida["duplicada"])
        self.assertEqual(repetida["venda_id"], venda["venda_id"])
        reaberta = self.caixa.abrir("PDV-01", self.operador, 0)
        self.assertEqual(reaberta["status"], "ABERTA")
        with self.assertRaises(CaixaError):
            self.caixa.abrir("PDV-01", self.operador, 0)

    def test_divergencia_exige_justificativa_e_pin_gerencial(self):
        sessao = self.caixa.abrir("PDV-02", self.operador, 0)["sessao_caixa_id"]
        contagens = {"DINHEIRO": 1, "PIX": 0, "DEBITO": 0, "CREDITO": 0, "VOUCHER": 0}
        with self.assertRaisesRegex(CaixaError, "justificativa"):
            self.caixa.fechar(sessao, self.operador, contagens)
        with self.assertRaisesRegex(CaixaError, "autorização"):
            self.caixa.fechar(sessao, self.operador, contagens, "Diferença na contagem")
        resultado = self.caixa.fechar(sessao, self.operador, contagens, "Diferença na contagem", "8472")
        self.assertEqual(resultado["divergencias"]["DINHEIRO"], 1)
        self.assertEqual(resultado["autorizador_id"], self.gerente)

    def test_recebimento_gera_parcelas_custo_medio_e_idempotencia_estrita(self):
        fornecedor = self.compras.cadastrar_fornecedor({"nome": "Atacado Central"})["fornecedor_id"]
        compra = self.compras.criar_compra(self.operador, {
            "fornecedor_id": fornecedor, "documento_ref": "NF-SEM-INTEGRACAO",
            "itens": [{"produto_id": self.produto, "quantidade": 3, "custo_unitario": 2}],
        })
        with self.db.connect() as conn:
            compra_item_id = int(conn.execute("SELECT id FROM compras_itens WHERE compra_id=?", (compra["compra_id"],)).fetchone()[0])
        payload = {
            "aceito": True, "chave_idempotencia": "recebimento-chave-0001",
            "data_vencimento_base": "2099-01-10", "total_parcelas": 2,
            "itens": [{"compra_item_id": compra_item_id, "quantidade": 3, "custo_unitario": 2}],
        }
        primeiro = self.compras.receber_compra(compra["compra_id"], self.operador, payload)
        repetido = self.compras.receber_compra(compra["compra_id"], self.operador, payload)
        self.assertTrue(repetido["duplicado"])
        self.assertEqual(len(primeiro["contas_pagar"]), 2)
        self.assertEqual(sum(round(x["valor_original"] * 100) for x in primeiro["contas_pagar"]), 600)
        payload_divergente = {**payload, "total_parcelas": 3}
        with self.assertRaisesRegex(ComprasError, "conteúdo diferente"):
            self.compras.receber_compra(compra["compra_id"], self.operador, payload_divergente)
        with self.db.connect() as conn:
            p = conn.execute("SELECT estoque_atual,preco_custo FROM produtos WHERE id=?", (self.produto,)).fetchone()
            self.assertEqual(round(p["estoque_atual"], 4), 8)
            self.assertEqual(round(p["preco_custo"], 4), 1.375)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM contas_pagar WHERE recebimento_id=?", (primeiro["recebimento_id"],)).fetchone()[0], 2)

    def test_lotes_fefo_ignora_vencido_e_registra_alocacao(self):
        fornecedor = self.compras.cadastrar_fornecedor({"nome": "Hortifruti"})["fornecedor_id"]
        self.cadastros.definir_controle_lote_validade(self.produto, True)
        hoje = date.today()
        vencimento_mais_proximo = (hoje + timedelta(days=10)).isoformat()
        vencimento_mais_distante = (hoje + timedelta(days=50)).isoformat()
        lotes = []
        for indice, (codigo, validade) in enumerate([
            ("LOTE-LONGO", vencimento_mais_distante), ("LOTE-CURTO", vencimento_mais_proximo),
        ]):
            comp = self.compras.criar_compra(self.operador, {
                "fornecedor_id": fornecedor, "itens": [{"produto_id": self.produto, "quantidade": 2, "custo_unitario": 1}],
            })
            with self.db.connect() as conn:
                item_id = int(conn.execute("SELECT id FROM compras_itens WHERE compra_id=?", (comp["compra_id"],)).fetchone()[0])
            self.compras.receber_compra(comp["compra_id"], self.operador, {
                "aceito": True, "chave_idempotencia": f"fefo-chave-{indice:012d}",
                "data_vencimento_base": "2099-02-01", "itens": [{
                    "compra_item_id": item_id, "quantidade": 2, "lote_codigo": codigo, "data_validade": validade,
                }],
            })
            with self.db.connect() as conn:
                lotes.append(int(conn.execute("SELECT id FROM estoque_lotes WHERE lote_codigo=?", (codigo,)).fetchone()[0]))
        with self.db.atomic_tx() as conn:
            conn.execute(
                """INSERT INTO estoque_lotes(produto_id,lote_codigo,data_validade,custo_unitario,quantidade_recebida,
                   quantidade_disponivel,origem,criado_em) VALUES (?,?,date('now','localtime','-1 day'),1,1,1,'AJUSTE',?)""",
                (self.produto, "LOTE-VENCIDO", "2026-12-07"),
            )
            conn.execute("UPDATE produtos SET estoque_atual=estoque_atual+1 WHERE id=?", (self.produto,))
        sessao = self.caixa.abrir("PDV-FEFO", self.operador, 0)["sessao_caixa_id"]
        venda = self.pdv.finalizar_venda(self.operador, {
            "uuid_local": "b1234567-1234-4234-9234-123456789abc", "terminal_id": "PDV-FEFO",
            "sessao_caixa_id": sessao, "itens": [{"produto_id": self.produto, "quantidade": 3}],
            "pagamentos": [{"forma_pagamento": "DINHEIRO", "valor": 30}],
        })
        with self.db.connect() as conn:
            alocacoes = conn.execute(
                """SELECT vl.lote_id,vl.quantidade,l.lote_codigo FROM venda_lotes vl
                   JOIN venda_itens vi ON vi.id=vl.venda_item_id JOIN estoque_lotes l ON l.id=vl.lote_id
                   WHERE vi.venda_id=? ORDER BY CASE WHEN l.data_validade IS NULL THEN 1 ELSE 0 END,
                   date(l.data_validade),l.id""", (venda["venda_id"],),
            ).fetchall()
            self.assertEqual(sum(row["quantidade"] for row in alocacoes), 3)
            self.assertEqual(alocacoes[0]["lote_id"], lotes[1])
            self.assertEqual(alocacoes[0]["quantidade"], 2)
            vencido = conn.execute("SELECT quantidade_disponivel FROM estoque_lotes WHERE lote_codigo='LOTE-VENCIDO'").fetchone()[0]
            self.assertEqual(vencido, 1)

    def test_sku_qr_e_identificador_adicional_sao_consultaveis(self):
        codigo_qr = "https://mercado.local/p/789\u00e7aixa?lote=A-1"
        self.cadastros.adicionar_identificador(self.produto, codigo_qr, "QR")
        consultado = self.cadastros.consultar_produto(codigo_qr)
        self.assertEqual(consultado["sku"], "SKU-1")
        self.assertEqual(self.cadastros.consultar_produto("SKU-1")["id"], self.produto)
        with self.assertRaises(CadastrosError):
            self.cadastros.adicionar_identificador(self.produto, "SKU-1", "QR")

    def test_consultas_operacionais_de_fornecedores_e_compras(self):
        fornecedor = self.compras.cadastrar_fornecedor({"nome": "Atacado Consultável"})["fornecedor_id"]
        compra = self.compras.criar_compra(self.operador, {
            "fornecedor_id": fornecedor,
            "itens": [{"produto_id": self.produto, "quantidade": 2, "custo_unitario": 1.5}],
        })
        self.assertEqual(self.compras.listar_fornecedores("consultável")[0]["fornecedor_id"], fornecedor)
        lista = self.compras.listar_compras("ABERTA", 999)
        self.assertEqual(lista[0]["compra_id"], compra["compra_id"])
        self.assertEqual(lista[0]["total_itens"], 1)
        detalhe = self.compras.obter_compra(compra["compra_id"])
        self.assertEqual(detalhe["itens"][0]["sku"], "SKU-1")
        self.assertEqual(detalhe["recebimentos"], [])
        self.assertIsNone(self.compras.obter_compra(9999))
        with self.assertRaises(ComprasError):
            self.compras.listar_compras("DESCONHECIDA")


if __name__ == "__main__":
    unittest.main()

import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from database.db_manager import DatabaseManager
from modules.caixa.service import CaixaService
from modules.pdv.service import PdvService
from modules.pdv.cancelamento_service import VendaCancelamentoError, VendaCancelamentoService

SCHEMA = Path(__file__).resolve().parents[1] / "database" / "schema.sql"


class TestCancelamentoVenda(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DatabaseManager(str(Path(self.tmp.name) / "cancelamento.db"), str(SCHEMA))
        senha, salt = self.db.hash_secret("senha")
        pin, pin_salt = self.db.hash_secret("2468")
        with self.db.atomic_tx() as c:
            c.execute("INSERT INTO usuarios(nome,login,senha_hash,salt,perfil,criado_em) VALUES('Operador','op',?,?, 'OPERADOR','2026-01-01')", (senha, salt))
            self.operador = c.execute("SELECT id FROM usuarios WHERE login='op'").fetchone()[0]
            c.execute("INSERT INTO usuarios(nome,login,senha_hash,salt,pin_gerente_hash,pin_gerente_salt,perfil,criado_em) VALUES('Gerente','ger',?,?,?,?,'GERENTE','2026-01-01')", (senha, salt, pin, pin_salt))
            self.gerente = c.execute("SELECT id FROM usuarios WHERE login='ger'").fetchone()[0]
            c.execute("INSERT INTO produtos(codigo_interno,descricao,unidade,preco_custo,preco_venda,estoque_atual,atualizado_em) VALUES('S','Simples','UN',2,10,20,'2026-01-01')")
            self.simples = c.execute("SELECT id FROM produtos WHERE codigo_interno='S'").fetchone()[0]
            c.execute("INSERT INTO produtos(codigo_interno,descricao,unidade,preco_custo,preco_venda,estoque_atual,atualizado_em,controla_lote_validade) VALUES('L','Lote','UN',3,5,4,'2026-01-01',1)")
            self.lote_produto = c.execute("SELECT id FROM produtos WHERE codigo_interno='L'").fetchone()[0]
            for codigo, validade in [('L-ANTIGO',(date.today()+timedelta(days=3)).isoformat()),('L-NOVO',(date.today()+timedelta(days=30)).isoformat())]:
                c.execute("INSERT INTO estoque_lotes(produto_id,lote_codigo,data_validade,custo_unitario,quantidade_recebida,quantidade_disponivel,origem) VALUES(?,?,?,3,2,2,'AJUSTE')", (self.lote_produto,codigo,validade))
        self.sessao = CaixaService(self.db).abrir("PDV-1", self.operador)["sessao_caixa_id"]
        self.pdv = PdvService(self.db)
        self.svc = VendaCancelamentoService(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def _venda(self, produto=None, qtd=2, valor=20, **kwargs):
        produto = produto or self.simples
        return self.pdv.finalizar_venda(self.operador, {
            "uuid_local": kwargs.get("uuid", "c1234567-1234-4234-9234-123456789abc"),
            "terminal_id": "PDV-1", "sessao_caixa_id": self.sessao,
            "itens": [{"produto_id": produto, "quantidade": qtd}],
            "pagamentos": [{"forma_pagamento": kwargs.get("forma", "DINHEIRO"), "valor": valor}],
            "troco": 0,
        })["venda_id"]

    def _cancelar(self, venda, **kwargs):
        return self.svc.cancelar(venda, self.operador, kwargs.get("pin", "2468"), kwargs.get("motivo", "Erro no caixa"), kwargs.get("sessao", self.sessao))

    def test_dinheiro_reposicao_sangria_status_e_auditoria(self):
        venda = self._venda()
        resultado = self._cancelar(venda)
        self.assertEqual(resultado["valor"], 20)
        self.assertEqual(resultado["autorizador_usuario_id"], self.gerente)
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT status FROM vendas WHERE id=?", (venda,)).fetchone()[0], "CANCELADA")
            self.assertEqual(c.execute("SELECT status_transacao FROM venda_pagamentos WHERE venda_id=?", (venda,)).fetchone()[0], "CANCELADA")
            self.assertEqual(c.execute("SELECT estoque_atual FROM produtos WHERE id=?", (self.simples,)).fetchone()[0], 20)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM caixas_movimentos WHERE sessao_id=? AND tipo='SANGRIA'", (self.sessao,)).fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT valor FROM caixas_movimentos WHERE sessao_id=?", (self.sessao,)).fetchone()[0], 20)
            self.assertEqual(c.execute("SELECT motivo FROM venda_cancelamentos WHERE venda_id=?", (venda,)).fetchone()[0], "Erro no caixa")
            self.assertEqual(c.execute("SELECT COUNT(*) FROM logs_auditoria WHERE acao='CANCELAMENTO_VENDA' AND registro_id=?", (str(venda),)).fetchone()[0], 1)

    def test_repeticao_mesmo_motivo_idempotente_e_divergente_recusada(self):
        venda = self._venda()
        primeiro = self._cancelar(venda)
        repetido = self._cancelar(venda)
        self.assertTrue(repetido["duplicado"])
        self.assertEqual(primeiro["id"], repetido["id"])
        with self.assertRaises(VendaCancelamentoError):
            self._cancelar(venda, motivo="Outro motivo")
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM caixas_movimentos WHERE tipo='SANGRIA'").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM estoque_kardex WHERE tipo_movimento='CANCELAMENTO_VENDA'").fetchone()[0], 1)

    def test_restaura_alocacoes_dos_mesmos_lotes_fefo(self):
        with self.db.connect() as c:
            inicial = dict((r["lote_codigo"],r["quantidade_disponivel"]) for r in c.execute("SELECT lote_codigo,quantidade_disponivel FROM estoque_lotes"))
        venda = self._venda(self.lote_produto, 3, 15, uuid="d1234567-1234-4234-9234-123456789abc")
        self._cancelar(venda)
        with self.db.connect() as c:
            depois = dict((r["lote_codigo"],r["quantidade_disponivel"]) for r in c.execute("SELECT lote_codigo,quantidade_disponivel FROM estoque_lotes"))
            movimentos = c.execute("SELECT lote_id,quantidade FROM estoque_kardex WHERE tipo_movimento='CANCELAMENTO_VENDA' AND referencia_id=?", (venda,)).fetchall()
            self.assertEqual(c.execute("SELECT estoque_atual FROM produtos WHERE id=?", (self.lote_produto,)).fetchone()[0], 4)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM caixas_movimentos WHERE tipo='SANGRIA'").fetchone()[0], 1)
            self.assertEqual(len(movimentos), 2)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM venda_lotes WHERE venda_item_id IN (SELECT id FROM venda_itens WHERE venda_id=?)", (venda,)).fetchone()[0], 2)
        self.assertEqual(depois, inicial)

    def test_sessao_ausente_fechada_ou_de_outro_operador_rejeita(self):
        venda = self._venda()
        with self.assertRaises(VendaCancelamentoError):
            self._cancelar(venda, sessao=99999)
        CaixaService(self.db).fechar(self.sessao, self.operador, {"DINHEIRO":20,"PIX":0,"DEBITO":0,"CREDITO":0,"VOUCHER":0})
        with self.assertRaises(VendaCancelamentoError):
            self._cancelar(venda)
        self.assertEqual(self._estado(venda)["status"], "FINALIZADA")

    def test_pin_e_motivo_invalidos_sem_mutacao(self):
        venda = self._venda()
        with self.assertRaises(VendaCancelamentoError): self._cancelar(venda, pin="0000")
        with self.assertRaises(VendaCancelamentoError): self._cancelar(venda, motivo="  ")
        self._assert_sem_mutacao(venda)

    def test_venda_ausente_e_nao_finalizada_rejeitam(self):
        with self.assertRaises(VendaCancelamentoError): self._cancelar(99999)
        venda = self._venda()
        with self.db.atomic_tx() as c: c.execute("UPDATE vendas SET status='CANCELADA' WHERE id=?", (venda,))
        with self.assertRaises(VendaCancelamentoError): self._cancelar(venda)

    def test_pagamento_cancelado_nao_dinheiro_ou_soma_incorreta_rejeitam(self):
        for i, (forma, status, valor) in enumerate([("DINHEIRO","CANCELADA",20),("PIX","RECEBIDO_DINHEIRO",20),("DINHEIRO","RECEBIDO_DINHEIRO",19)]):
            venda = self._venda(uuid=f"e1234567-1234-4234-9234-123456789ab{i}")
            with self.db.atomic_tx() as c:
                c.execute("UPDATE venda_pagamentos SET forma_pagamento=?,status_transacao=?,valor=? WHERE venda_id=?", (forma,status,valor,venda))
            with self.assertRaises(VendaCancelamentoError): self._cancelar(venda)
            self._assert_sem_mutacao(venda, payment_not_cancelled=(status != "CANCELADA"))

    def test_lote_sem_alocacao_aborta_sem_mutacao(self):
        venda = self._venda(self.lote_produto, 1, 5, uuid="f1234567-1234-4234-9234-123456789abc")
        with self.db.atomic_tx() as c: c.execute("DELETE FROM venda_lotes WHERE venda_item_id IN (SELECT id FROM venda_itens WHERE venda_id=?)", (venda,))
        saldo = self._estoque(self.lote_produto)
        with self.assertRaises(VendaCancelamentoError): self._cancelar(venda)
        self.assertEqual(self._estoque(self.lote_produto), saldo)
        self._assert_sem_mutacao(venda)

    def test_falha_kardex_reverte_tudo_inclusive_auditoria_e_sangria(self):
        venda = self._venda()
        with self.db.atomic_tx() as c:
            c.execute("CREATE TRIGGER falha_kardex_cancel BEFORE INSERT ON estoque_kardex WHEN NEW.tipo_movimento='CANCELAMENTO_VENDA' BEGIN SELECT RAISE(ABORT,'falha kardex'); END")
        with self.assertRaises(sqlite3.IntegrityError): self._cancelar(venda)
        self._assert_sem_mutacao(venda)
        with self.db.connect() as c: self.assertEqual(c.execute("SELECT COUNT(*) FROM logs_auditoria WHERE acao='CANCELAMENTO_VENDA'").fetchone()[0], 0)

    def _estoque(self, produto):
        with self.db.connect() as c: return c.execute("SELECT estoque_atual FROM produtos WHERE id=?", (produto,)).fetchone()[0]

    def _estado(self, venda):
        with self.db.connect() as c: return dict(c.execute("SELECT status FROM vendas WHERE id=?", (venda,)).fetchone())

    def _assert_sem_mutacao(self, venda, payment_not_cancelled=True):
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT status FROM vendas WHERE id=?", (venda,)).fetchone()[0], "FINALIZADA")
            if payment_not_cancelled:
                self.assertNotEqual(c.execute("SELECT status_transacao FROM venda_pagamentos WHERE venda_id=?", (venda,)).fetchone()[0], "CANCELADA")
            self.assertEqual(c.execute("SELECT COUNT(*) FROM venda_cancelamentos WHERE venda_id=?", (venda,)).fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM caixas_movimentos WHERE tipo='SANGRIA'").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

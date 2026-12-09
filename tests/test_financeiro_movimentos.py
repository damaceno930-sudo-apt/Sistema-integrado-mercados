import tempfile
import unittest
from pathlib import Path

from database.db_manager import DatabaseManager
from modules.financeiro.service import FinanceiroError, FinanceiroService

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "database" / "schema.sql"


class TestFinanceiroMovimentos(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DatabaseManager(str(Path(self.tmp.name) / "financeiro.db"), str(SCHEMA))
        self.svc = FinanceiroService(self.db)
        with self.db.atomic_tx() as conn:
            self.usuario = conn.execute("INSERT INTO usuarios(nome,login,senha_hash,salt,perfil,criado_em) VALUES('Teste','fin-test','h','s','ADMIN','2026-01-01')").lastrowid
            self.cliente = conn.execute("INSERT INTO clientes(nome,criado_em) VALUES('Cliente teste','2026-01-01')").lastrowid

    def tearDown(self):
        self.tmp.cleanup()

    def ap(self, valor=100):
        return self.svc.criar_conta_pagar("Fornecedor", valor, "2026-12-01")[0]["id"]

    def test_baixa_parcial_total_ator_e_movimentos(self):
        conta = self.ap(100)
        parcial = self.svc.baixar_conta_pagar(conta, 25, self.usuario, "ap-parcial-001")
        self.assertEqual(parcial["status"], "PARCIAL")
        final = self.svc.baixar_conta_pagar(conta, 75, self.usuario, "ap-final-001")
        self.assertEqual(final["status"], "PAGA")
        with self.db.connect() as conn:
            rows = conn.execute("SELECT valor_centavos,usuario_id FROM financeiro_movimentos_ap WHERE conta_pagar_id=? ORDER BY id", (conta,)).fetchall()
        self.assertEqual([tuple(r) for r in rows], [(2500, self.usuario), (7500, self.usuario)])

    def test_excedente_valor_invalido_e_rejeicao_nao_gravam_movimento(self):
        conta = self.ap(10)
        with self.assertRaises(FinanceiroError):
            self.svc.baixar_conta_pagar(conta, 10.001)
        with self.assertRaises(FinanceiroError):
            self.svc.baixar_conta_pagar(conta, 11)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM financeiro_movimentos_ap").fetchone()[0], 0)

    def test_idempotencia_retorna_resultado_e_rejeita_payload_divergente(self):
        conta = self.ap(20)
        primeira = self.svc.baixar_conta_pagar(conta, 4, self.usuario, "chave-unica-ap")
        repetida = self.svc.baixar_conta_pagar(conta, 4, self.usuario, "chave-unica-ap")
        self.assertEqual(primeira, repetida)
        with self.assertRaises(FinanceiroError):
            self.svc.baixar_conta_pagar(conta, 5, self.usuario, "chave-unica-ap")
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM financeiro_movimentos_ap").fetchone()[0], 1)

    def test_criar_ar_parcelado_e_saldo_devedor_centavos_deterministicos(self):
        titulos = self.svc.criar_conta_receber(self.cliente, 10.01, "2026-12-01", 3)
        self.assertEqual([round(t["valor_original"] * 100) for t in titulos], [334, 334, 333])
        with self.db.connect() as conn:
            saldo = conn.execute("SELECT saldo_devedor FROM clientes WHERE id=?", (self.cliente,)).fetchone()[0]
        self.assertEqual(round(saldo * 100), 1001)

    def test_cliente_inexistente_nao_cria_titulos(self):
        with self.assertRaises(FinanceiroError):
            self.svc.criar_conta_receber(999999, 10, "2026-12-01")
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM contas_receber").fetchone()[0], 0)

    def test_recebimento_idempotente_nao_debita_cliente_duas_vezes(self):
        conta = self.svc.criar_conta_receber(self.cliente, 30, "2026-12-01")[0]["id"]
        primeiro = self.svc.receber_conta(conta, 10, self.usuario, "ar-chave-001")
        self.assertEqual(primeiro, self.svc.receber_conta(conta, 10, self.usuario, "ar-chave-001"))
        with self.db.connect() as conn:
            saldo = conn.execute("SELECT saldo_devedor FROM clientes WHERE id=?", (self.cliente,)).fetchone()[0]
            mov = conn.execute("SELECT valor_centavos,usuario_id FROM financeiro_movimentos_ar WHERE conta_receber_id=?", (conta,)).fetchone()
        self.assertEqual(round(saldo * 100), 2000)
        self.assertEqual(tuple(mov), (1000, self.usuario))
        with self.assertRaises(FinanceiroError):
            self.svc.receber_conta(conta, 11, self.usuario, "ar-chave-001")

    def test_rollback_da_criacao_quando_venda_invalida(self):
        with self.assertRaises(Exception):
            self.svc.criar_conta_receber(self.cliente, 12, "2026-12-01", 2, venda_id=999999)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM contas_receber").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT saldo_devedor FROM clientes WHERE id=?", (self.cliente,)).fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

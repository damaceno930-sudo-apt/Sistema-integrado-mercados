import unittest

from modules.pagamentos.service import PagamentosNaoConfigurados, PagamentosService


class TestPagamentosSemProvedor(unittest.TestCase):
    def test_autorizacao_nao_fabrica_aprovacao_nem_referencia(self):
        servico = PagamentosService(db=None)
        with self.assertRaises(PagamentosNaoConfigurados) as erro:
            servico.autorizar_transacao({"forma_pagamento": "PIX", "valor": 10})
        self.assertIn("não estão habilitados", str(erro.exception))


if __name__ == "__main__":
    unittest.main()

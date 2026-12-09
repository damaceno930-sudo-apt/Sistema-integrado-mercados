import tempfile
import unittest
from pathlib import Path

from cliente_pdv.gaveta import ControladorGaveta


class TestControladorGaveta(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "fila.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_desativada_por_padrao_nao_envia_comando(self):
        chamadas = []
        gaveta = ControladorGaveta(self.db_path, {"ativa": False}, lambda *args: chamadas.append(args))
        resposta = gaveta.abrir_uma_vez("venda-001")
        self.assertEqual(resposta["estado"], "DESATIVADA")
        self.assertEqual(chamadas, [])

    def test_escpos_envia_no_maximo_uma_vez_por_evento(self):
        chamadas = []
        gaveta = ControladorGaveta(
            self.db_path,
            {"ativa": True, "modo": "tcp_raw", "host": "127.0.0.1", "porta": 9100, "pino": 1,
             "pulso_ligado_ms": 100, "pulso_desligado_ms": 120},
            lambda comando, config: chamadas.append((comando, config)),
        )
        primeira = gaveta.abrir_uma_vez("venda-002")
        segunda = gaveta.abrir_uma_vez("venda-002")
        self.assertEqual(primeira["estado"], "COMANDO_ENVIADO")
        self.assertEqual(chamadas[0][0], bytes((0x1B, 0x70, 1, 50, 60)))
        self.assertEqual(segunda["estado"], "COMANDO_ENVIADO")
        self.assertEqual(len(chamadas), 1)

    def test_resultado_desconhecido_nao_reenvia_automaticamente(self):
        chamadas = []
        def falhar(*args):
            chamadas.append(args)
            raise TimeoutError("sem resposta")
        gaveta = ControladorGaveta(self.db_path, {"ativa": True, "modo": "tcp_raw"}, falhar)
        primeira = gaveta.abrir_uma_vez("venda-003")
        segunda = gaveta.abrir_uma_vez("venda-003")
        self.assertEqual(primeira["estado"], "RESULTADO_DESCONHECIDO")
        self.assertEqual(segunda["estado"], "RESULTADO_DESCONHECIDO")
        self.assertEqual(len(chamadas), 1)

    def test_bloqueia_pino_e_duracao_fora_da_faixa(self):
        gaveta = ControladorGaveta(self.db_path, {"ativa": True, "pino": 3})
        resultado = gaveta.abrir_uma_vez("venda-004")
        self.assertEqual(resultado["estado"], "RESULTADO_DESCONHECIDO")
        self.assertIn("não repetir", resultado["detalhe"])


if __name__ == "__main__":
    unittest.main()

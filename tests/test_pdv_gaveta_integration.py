import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cliente_pdv.pdv_app import criar_cliente_pdv


class FakeResponse:
    status = 201

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps({"venda_id": 77, "total": 10, "duplicada": False}).encode("utf-8")


class TestGavetaIntegradaAoProxyPdv(unittest.TestCase):
    def test_venda_aceita_dispara_gaveta_no_maximo_uma_vez_por_uuid(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"HOME": tmp}, clear=False):
            app = criar_cliente_pdv(iniciar_sync=False)
            app.testing = True
            controlador = app.extensions["pdv_gaveta"]
            controlador.config = {"ativa": True, "modo": "tcp_raw", "host": "127.0.0.1", "porta": 9100}
            comandos = []
            controlador.sender = lambda comando, _cfg: comandos.append(comando)
            cliente = app.test_client()
            cliente.get("/")
            payload = {
                "uuid_local": "abcde123-1234-4234-9234-123456789abc",
                "terminal_id": "CAIXA-01", "sessao_caixa_id": 15,
                "itens": [{"produto_id": 1, "quantidade": 1}],
                "pagamentos": [
                    {"forma_pagamento": "DINHEIRO", "valor": 5},
                    {"forma_pagamento": "DINHEIRO", "valor": 5},
                ],
                "valor_recebido_dinheiro": 12, "troco": 2,
            }
            with patch("cliente_pdv.pdv_app.request.urlopen", return_value=FakeResponse()):
                primeira = cliente.post("/api/pdv/finalizar", json=payload)
                segunda = cliente.post("/api/pdv/finalizar", json=payload)
            self.assertEqual(primeira.status_code, 201)
            self.assertEqual(primeira.json["gaveta"]["estado"], "COMANDO_ENVIADO")
            self.assertEqual(segunda.status_code, 201)
            self.assertEqual(len(comandos), 2)
            app.extensions["pdv_sync_shutdown"]()


if __name__ == "__main__":
    unittest.main()

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cliente_pdv.pdv_app import criar_cliente_pdv


class TestClientePdvImpressao(unittest.TestCase):
    def test_proxy_encaminha_html_para_servidor_central(self):
        caminhos = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                caminhos.append(self.path)
                corpo = b"<!doctype html><html><body>RECIBO NAO FISCAL</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(corpo)))
                self.end_headers()
                self.wfile.write(corpo)

            def log_message(self, *_args):
                return

        servidor = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=servidor.serve_forever, daemon=True)
        thread.start()
        app = None
        try:
            with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {"HOME": tmp}, clear=False):
                pasta = Path(tmp) / ".config" / "sistema-integrado-pdv"
                pasta.mkdir(parents=True)
                (pasta / "config_pdv.json").write_text(json.dumps({
                    "servidor_lan_url": f"http://127.0.0.1:{servidor.server_port}",
                    "terminal_id": "CAIXA-01", "usuario_terminal": "", "senha_terminal": "",
                    "gaveta": {"ativa": False, "modo": "tcp_raw", "host": "", "porta": 9100},
                }), encoding="utf-8")
                app = criar_cliente_pdv(iniciar_sync=False)
                cliente = app.test_client()
                self.assertEqual(cliente.get("/").status_code, 200)
                resposta = cliente.get("/api/pdv/vendas/17/recibo/imprimir")
                self.assertEqual(resposta.status_code, 200)
                self.assertIn("RECIBO NAO FISCAL", resposta.get_data(as_text=True))
                relatorio = cliente.get("/api/caixa/sessoes/9/relatorio/imprimir")
                self.assertEqual(relatorio.status_code, 200)
                self.assertIn("RECIBO NAO FISCAL", relatorio.get_data(as_text=True))
                self.assertEqual(caminhos, [
                    "/api/pdv/vendas/17/recibo/imprimir",
                    "/api/caixa/sessoes/9/relatorio/imprimir",
                ])
        finally:
            if app is not None:
                app.extensions["pdv_sync_shutdown"]()
            servidor.shutdown()
            servidor.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()

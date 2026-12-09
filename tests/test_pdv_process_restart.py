"""Integração do cliente PDV com parada/reinício real de processo e fila SQLite persistente."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import request
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent

_CHILD_SERVICE = r"""
import os
import signal
import sys
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from cliente_pdv.pdv_app import criar_cliente_pdv
from werkzeug.serving import make_server

app = criar_cliente_pdv(iniciar_sync=True, intervalo_sync_seg=0.05)
server = make_server("127.0.0.1", 0, app, threaded=True)
ready = Path(sys.argv[2])
temp = ready.with_suffix(".tmp")
temp.write_text(str(server.server_port), encoding="ascii")
os.replace(temp, ready)
def interromper(signum, _frame):
    raise SystemExit(128 + signum)
signal.signal(signal.SIGTERM, interromper)
try:
    server.serve_forever()
finally:
    app.extensions["pdv_sync_shutdown"](timeout_seg=5.0)
"""


class ServidorLanFalso:
    """Servidor de teste que aceita ou recusa venda por UUID e registra cada tentativa."""

    def __init__(self):
        self.resultados: dict[str, int] = {}
        self.requisicoes: list[dict] = []
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                tamanho = int(self.headers.get("Content-Length", 0))
                try:
                    payload = json.loads(self.rfile.read(tamanho).decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    payload = {}
                uuid_local = str(payload.get("uuid_local", ""))
                with outer._lock:
                    outer.requisicoes.append(payload)
                    codigo = outer.resultados.get(uuid_local, 201)
                corpo = (
                    {"erro": "Dados inválidos; venda requer conferência."}
                    if codigo == 400
                    else {"venda_id": "TESTE-" + uuid_local[:8]}
                )
                dados = json.dumps(corpo).encode("utf-8")
                self.send_response(codigo)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(dados)))
                self.end_headers()
                self.wfile.write(dados)

            def log_message(self, *_args):
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def fechar(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


class TestReinicioRealClientePdv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pdv-restart-")
        self.raiz_tmp = Path(self.tmp.name)
        self.processos: list[subprocess.Popen] = []
        self.logs = []
        self.cookies_locais = {}
        if os.name == "nt":
            self.config_dir = self.raiz_tmp / "localappdata" / "SistemaIntegradoPDV"
            self.env_base = {**os.environ, "LOCALAPPDATA": str(self.raiz_tmp / "localappdata")}
        else:
            home = self.raiz_tmp / "home"
            self.config_dir = home / ".config" / "sistema-integrado-pdv"
            self.env_base = {**os.environ, "HOME": str(home)}
        pythonpath = str(ROOT)
        if self.env_base.get("PYTHONPATH"):
            pythonpath += os.pathsep + self.env_base["PYTHONPATH"]
        self.env_base["PYTHONPATH"] = pythonpath
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.caminho_config = self.config_dir / "config_pdv.json"
        self.caminho_fila = self.config_dir / "fila_pdv.db"
        self.upstream = None

    def tearDown(self):
        for processo in self.processos:
            self._parar_processo(processo)
        if self.upstream is not None:
            self.upstream.fechar()
        for log in self.logs:
            log.close()
        self.tmp.cleanup()

    def _gravar_config(self, servidor_url: str):
        self.caminho_config.write_text(
            json.dumps(
                {
                    "servidor_lan_url": servidor_url,
                    "terminal_id": "CAIXA-TESTE-RESTART",
                    "usuario_terminal": "",
                    "senha_terminal": "",
                }
            ),
            encoding="utf-8",
        )

    def _iniciar_processo(self) -> tuple[subprocess.Popen, str]:
        marcador = self.raiz_tmp / f"pronto-{len(self.processos)}.txt"
        log = (self.raiz_tmp / f"processo-{len(self.processos)}.log").open("w", encoding="utf-8")
        self.logs.append(log)
        processo = subprocess.Popen(
            [sys.executable, "-c", _CHILD_SERVICE, str(ROOT), str(marcador)],
            cwd=str(ROOT),
            env=self.env_base,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        self.processos.append(processo)
        limite = time.monotonic() + 10
        ultimo_erro = ""
        while time.monotonic() < limite:
            if processo.poll() is not None:
                log.flush()
                ultimo_erro = log.name + "\n" + Path(log.name).read_text(encoding="utf-8", errors="replace")
                self.fail(f"Processo PDV terminou antes de iniciar (código {processo.returncode}):\n{ultimo_erro}")
            if marcador.exists():
                try:
                    porta = marcador.read_text(encoding="ascii").strip()
                    url = f"http://127.0.0.1:{porta}"
                    self._abrir_sessao_local(url)
                    self._get_json(url + "/api/pdv/fila")
                    return processo, url
                except Exception as exc:
                    ultimo_erro = repr(exc)
            time.sleep(0.05)
        self._parar_processo(processo)
        log.flush()
        self.fail(f"Cliente PDV não ficou pronto em 10 s. Último erro: {ultimo_erro}\n{Path(log.name).read_text(encoding='utf-8', errors='replace')}")

    @staticmethod
    def _parar_processo(processo: subprocess.Popen):
        if processo.poll() is None:
            processo.terminate()
        try:
            processo.wait(timeout=5)
        except subprocess.TimeoutExpired:
            processo.kill()
            processo.wait(timeout=5)

    def _cookie_local(self, url: str) -> str:
        partes = urlsplit(url)
        return self.cookies_locais.get(f"{partes.scheme}://{partes.netloc}", "")

    def _abrir_sessao_local(self, base_url: str) -> None:
        partes = urlsplit(base_url)
        origem = f"{partes.scheme}://{partes.netloc}"
        with request.urlopen(base_url + "/", timeout=1) as resposta:
            cabecalho = resposta.headers.get("Set-Cookie", "")
        cookie = cabecalho.split(";", 1)[0]
        if not cookie:
            raise RuntimeError("O cliente PDV não criou cookie de sessão local.")
        self.cookies_locais[origem] = cookie

    def _get_json(self, url: str) -> dict:
        cabecalhos = {"Cookie": self._cookie_local(url)} if self._cookie_local(url) else {}
        with request.urlopen(request.Request(url, headers=cabecalhos), timeout=1) as resposta:
            return json.loads(resposta.read().decode("utf-8"))

    def _post_json(self, url: str, payload: dict) -> tuple[int, dict]:
        cabecalhos = {"Content-Type": "application/json"}
        if self._cookie_local(url):
            cabecalhos["Cookie"] = self._cookie_local(url)
        req = request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=cabecalhos,
            method="POST",
        )
        with request.urlopen(req, timeout=3) as resposta:
            return resposta.status, json.loads(resposta.read().decode("utf-8"))

    def _aguardar_fila(self, base_url: str, pendentes: int, recusadas: int, timeout: float = 10):
        fim = time.monotonic() + timeout
        ultimo = None
        while time.monotonic() < fim:
            ultimo = self._get_json(base_url + "/api/pdv/fila")
            if ultimo == {"pendentes_fila": pendentes, "rejeitadas": recusadas}:
                return ultimo
            time.sleep(0.05)
        self.fail(f"Fila não chegou ao estado esperado; último estado: {ultimo}")

    def test_fila_e_recusada_sobrevivem_a_reinicio_real_e_recusa_nao_bloqueia_proxima(self):
        uuid_recusada = "REJEITADA-" + uuid.uuid4().hex
        uuid_aceita = "ACEITA-" + uuid.uuid4().hex
        payload_recusada = {
            "uuid_local": uuid_recusada,
            "terminal_id": "CAIXA-TESTE-RESTART",
            "sessao_caixa_id": 1,
            "itens": [{"codigo": "PROD-RECUSADO", "quantidade": 1}],
        }
        payload_aceita = {
            "uuid_local": uuid_aceita,
            "terminal_id": "CAIXA-TESTE-RESTART",
            "sessao_caixa_id": 1,
            "itens": [{"codigo": "PROD-ACEITO", "quantidade": 2}],
        }

        # Primeiro processo: servidor LAN indisponível; ambas as vendas são confirmadas na fila SQLite.
        self._gravar_config("http://127.0.0.1:9")
        processo_1, url_local_1 = self._iniciar_processo()
        for payload in (payload_recusada, payload_aceita):
            status, resposta = self._post_json(url_local_1 + "/api/pdv/finalizar", payload)
            self.assertEqual(status, 202)
            self.assertEqual(resposta["uuid_local"], payload["uuid_local"])
        self._aguardar_fila(url_local_1, pendentes=2, recusadas=0)
        self._parar_processo(processo_1)
        self.assertIsNotNone(processo_1.poll(), "o primeiro processo precisa ter terminado antes do restart")
        if os.name != "nt":
            self.assertEqual(processo_1.returncode, 128 + 15, "SIGTERM deve passar pelo shutdown coordenado")

        # Inspecionar o arquivo depois que o processo morreu: prova persistência em disco, não estado em memória.
        with sqlite3.connect(self.caminho_fila) as conn:
            recuperadas = conn.execute(
                "SELECT uuid_local, payload_json FROM fila_vendas ORDER BY rowid"
            ).fetchall()
        self.assertEqual([linha[0] for linha in recuperadas], [uuid_recusada, uuid_aceita])
        self.assertEqual(json.loads(recuperadas[0][1]), payload_recusada)

        # Segundo processo: uma venda é recusada definitivamente e a seguinte é aceita no mesmo ciclo.
        self.upstream = ServidorLanFalso()
        self.upstream.resultados[uuid_recusada] = 400
        self._gravar_config(self.upstream.url)
        processo_2, url_local_2 = self._iniciar_processo()
        self._aguardar_fila(url_local_2, pendentes=0, recusadas=1)
        ids_enviados = [r.get("uuid_local") for r in self.upstream.requisicoes]
        self.assertCountEqual(ids_enviados, [uuid_recusada, uuid_aceita])
        recusadas_api = self._get_json(url_local_2 + "/api/pdv/fila/recusadas")
        self.assertEqual(recusadas_api["total_rejeitadas"], 1)
        self.assertEqual(recusadas_api["recusadas"][0]["uuid_local"], uuid_recusada)
        self.assertIn("Dados inválidos", recusadas_api["recusadas"][0]["motivo"])
        self.assertNotIn("payload_json", recusadas_api["recusadas"][0])
        self.assertNotIn("itens", recusadas_api["recusadas"][0])

        # O payload recusado continua no banco local para auditoria, embora a rota de listagem o oculte.
        with sqlite3.connect(self.caminho_fila) as conn:
            arquivada = conn.execute(
                "SELECT payload_json FROM fila_rejeitadas WHERE uuid_local = ?", (uuid_recusada,)
            ).fetchone()
        self.assertIsNotNone(arquivada)
        self.assertEqual(json.loads(arquivada[0]), payload_recusada)

        # Terceiro processo: rejeitada permanece arquivada e não é reenviada automaticamente após outro restart.
        tentativas_antes = len(self.upstream.requisicoes)
        self._parar_processo(processo_2)
        processo_3, url_local_3 = self._iniciar_processo()
        self._aguardar_fila(url_local_3, pendentes=0, recusadas=1)
        time.sleep(0.2)
        self.assertEqual(len(self.upstream.requisicoes), tentativas_antes)
        self.assertEqual(
            self._get_json(url_local_3 + "/api/pdv/fila/recusadas")["total_rejeitadas"],
            1,
        )
        self._parar_processo(processo_3)


if __name__ == "__main__":
    unittest.main()

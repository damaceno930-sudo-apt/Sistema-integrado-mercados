import json
import logging
import os
import re
import secrets
import signal
import sqlite3
import threading
import uuid
from pathlib import Path
from urllib import error, request
from flask import Flask, jsonify, make_response, render_template, request as freq
from urllib.parse import urlencode, urlsplit

logger = logging.getLogger(__name__)


def _ajustar_permissao_local(caminho: str | Path, modo: int) -> None:
    if os.name != "nt":
        Path(caminho).chmod(modo)


def obter_pasta_pdv() -> Path:
    if os.name == "nt":
        # Correção auditoria: string com "\P" sem escape (SyntaxWarning); usa raw string.
        base = Path(os.environ.get("LOCALAPPDATA", r"C:\ProgramData")) / "SistemaIntegradoPDV"
    else:
        base = Path.home() / ".config" / "sistema-integrado-pdv"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    _ajustar_permissao_local(base, 0o700)
    return base


class SessaoServidor:
    """Login do terminal no servidor LAN (usuário com permissão PDV_VENDA) e guarda do token da sessão."""

    def __init__(self, servidor_url: str, usuario: str, senha: str, terminal_id: str = ""):
        self.servidor_url = servidor_url.rstrip("/")
        self.usuario = usuario or ""
        self.senha = senha or ""
        self.terminal_id = terminal_id
        self._token: str | None = None

    def _login(self) -> str | None:
        if not self.usuario or not self.senha:
            return None
        try:
            req = request.Request(
                f"{self.servidor_url}/api/login",
                data=json.dumps(
                    {"login": self.usuario, "senha": self.senha, "terminal_id": self.terminal_id}
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with request.urlopen(req, timeout=2.5) as resp:
                self._token = json.loads(resp.read().decode("utf-8")).get("token")
        except Exception:
            self._token = None
        return self._token

    def cabecalhos(self) -> dict[str, str]:
        token = self._token or self._login()
        return {"Authorization": f"Bearer {token}"} if token else {}

    def invalidar(self) -> None:
        self._token = None


# Códigos HTTP que significam "tente de novo depois" (rota/servidor indisponível ou terminal sem login/permissão).
# Qualquer outro 4xx é recusa definitiva da venda.
CODIGOS_TEMPORARIOS = (401, 403, 404, 408, 425, 429)


class FilaOfflineLocal:
    def __init__(self, db_path: str):
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS fila_vendas (
                    uuid_local TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    criado_em TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS fila_rejeitadas (
                    uuid_local TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    motivo TEXT NOT NULL,
                    rejeitado_em TEXT NOT NULL
                )
                """
            )
            conn.commit()
        _ajustar_permissao_local(self.db_path, 0o600)

    def enfileirar(self, uuid_local: str, payload: dict) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO fila_vendas (uuid_local, payload_json, criado_em) VALUES (?, ?, datetime('now', 'localtime'))",
                (uuid_local, json.dumps(payload, ensure_ascii=False)),
            )
            conn.commit()

    def pendentes(self) -> list[tuple[str, str]]:
        with sqlite3.connect(self.db_path) as conn:
            # Correção auditoria: criado_em tem resolução de 1 s; rowid garante a ordem real de chegada.
            return conn.execute("SELECT uuid_local, payload_json FROM fila_vendas ORDER BY rowid ASC").fetchall()

    def total_rejeitadas(self) -> int:
        with sqlite3.connect(self.db_path) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM fila_rejeitadas").fetchone()[0])

    def rejeitadas(self, limite: int = 100) -> list[dict[str, str]]:
        limite = max(1, min(int(limite), 100))
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT uuid_local,motivo,rejeitado_em FROM fila_rejeitadas ORDER BY rowid DESC LIMIT ?",
                (limite,),
            ).fetchall()
        return [dict(row) for row in rows]

    def rejeitar(self, uuid_local: str, motivo: str) -> None:
        """Move uma venda recusada pelo servidor (erro de dados) para fora da fila, sem perdê-la."""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO fila_rejeitadas (uuid_local, payload_json, motivo, rejeitado_em) "
                "SELECT uuid_local, payload_json, ?, datetime('now', 'localtime') FROM fila_vendas WHERE uuid_local = ?",
                (motivo, uuid_local),
            )
            conn.execute("DELETE FROM fila_vendas WHERE uuid_local = ?", (uuid_local,))
            conn.commit()

    def remover(self, uuid_local: str) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM fila_vendas WHERE uuid_local = ?", (uuid_local,))
            conn.commit()

    def sincronizar(self, servidor_url: str, timeout_seg: float = 1.5, sessao: "SessaoServidor | None" = None) -> int:
        enviados = 0
        url = f"{servidor_url.rstrip('/')}/api/pdv/finalizar"
        for uuid_local, payload_json in self.pendentes():
            try:
                req = request.Request(
                    url,
                    data=payload_json.encode("utf-8"),
                    headers={"Content-Type": "application/json", **(sessao.cabecalhos() if sessao else {})},
                    method="POST",
                )
                with request.urlopen(req, timeout=timeout_seg) as resp:
                    if 200 <= resp.status < 300:
                        self.remover(uuid_local)
                        enviados += 1
            except error.HTTPError as exc:
                # Correção auditoria: qualquer HTTPError travava a fila inteira para sempre (uma venda
                # recusada por dado inválido bloqueava todas as seguintes). Falha temporária (404/408/425/429/5xx)
                # tenta de novo depois; recusa definitiva (demais 4xx) vai para "rejeitadas" e a fila segue.
                if exc.code in (401, 403) and sessao:
                    sessao.invalidar()  # token vencido: o próximo ciclo faz login de novo
                if exc.code in CODIGOS_TEMPORARIOS or exc.code >= 500:
                    break
                motivo = f"HTTP {exc.code}"
                try:
                    corpo = json.loads(exc.read(65536).decode("utf-8"))
                    detalhe = corpo.get("erro") if isinstance(corpo, dict) else None
                    if isinstance(detalhe, str) and detalhe.strip():
                        motivo = " ".join(detalhe.split())[:240]
                except Exception:
                    pass
                self.rejeitar(uuid_local, motivo)
            except Exception:
                break
        return enviados


def criar_cliente_pdv(iniciar_sync: bool = True, intervalo_sync_seg: float = 5.0) -> Flask:
    try:
        intervalo_sync_seg = float(intervalo_sync_seg)
    except (TypeError, ValueError):
        raise ValueError("O intervalo de sincronização deve ser numérico.")
    if not 0.01 <= intervalo_sync_seg <= 3600:
        raise ValueError("O intervalo de sincronização deve estar entre 0,01 e 3600 segundos.")

    base_dir = Path(__file__).resolve().parent.parent
    pasta_pdv = obter_pasta_pdv()
    cfg_path = pasta_pdv / "config_pdv.json"
    cfg_padrao = {
        "servidor_lan_url": "http://127.0.0.1:8000",
        "terminal_id": "CAIXA-01",
        # Usuário do terminal no servidor (precisa da permissão PDV_VENDA). Preencha em config_pdv.json.
        "usuario_terminal": "",
        "senha_terminal": "",
    }
    if not cfg_path.exists():
        cfg_path.write_text(json.dumps(cfg_padrao, indent=2, ensure_ascii=False), encoding="utf-8")
    _ajustar_permissao_local(cfg_path, 0o600)
    cfg = {**cfg_padrao, **json.loads(cfg_path.read_text(encoding="utf-8"))}
    url_servidor = str(cfg.get("servidor_lan_url") or "").rstrip("/")
    parsed_url = urlsplit(url_servidor)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.hostname or parsed_url.username or parsed_url.password:
        raise ValueError("servidor_lan_url deve ser uma URL HTTP(S) válida, sem credenciais embutidas.")
    cfg["servidor_lan_url"] = url_servidor
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", str(cfg.get("terminal_id") or "")):
        raise ValueError("terminal_id inválido em config_pdv.json.")
    senha_env = os.environ.get("PDV_SENHA_TERMINAL")
    senha_config = str(cfg.get("senha_terminal") or "")
    if senha_env is not None:
        cfg["senha_terminal"] = senha_env
    elif senha_config:
        logger.warning("Credencial PDV está no arquivo de configuração; migre a senha para PDV_SENHA_TERMINAL.")
    fila = FilaOfflineLocal(str(pasta_pdv / "fila_pdv.db"))
    sessao = SessaoServidor(cfg["servidor_lan_url"], cfg["usuario_terminal"], cfg["senha_terminal"], cfg["terminal_id"])

    app = Flask(
        __name__,
        template_folder=str(base_dir / "templates"),
        static_folder=str(base_dir / "static"),
    )

    parar_sync = threading.Event()
    token_local = secrets.token_urlsafe(32)

    def _sync_bg():
        while not parar_sync.is_set():
            try:
                if fila.pendentes():
                    fila.sincronizar(cfg["servidor_lan_url"], sessao=sessao)
            except Exception:
                logger.exception("Falha inesperada no ciclo de sincronização do PDV.")
            parar_sync.wait(intervalo_sync_seg)

    thread_sync = None
    if iniciar_sync:
        thread_sync = threading.Thread(
            target=_sync_bg,
            name=f"pdv-sync-{cfg['terminal_id']}",
            daemon=True,
        )
        thread_sync.start()
    app.extensions["pdv_sync_stop_event"] = parar_sync
    app.extensions["pdv_sync_thread"] = thread_sync

    def encerrar_sync(timeout_seg: float = 5.0) -> bool:
        parar_sync.set()
        if thread_sync is None or thread_sync is threading.current_thread():
            return True
        thread_sync.join(timeout=max(0.0, float(timeout_seg)))
        return not thread_sync.is_alive()

    app.extensions["pdv_sync_shutdown"] = encerrar_sync

    @app.before_request
    def _proteger_api_local():
        if not freq.path.startswith("/api/") or freq.url_rule is None:
            return None
        origin = freq.headers.get("Origin")
        if origin and origin.rstrip("/") != freq.host_url.rstrip("/"):
            return jsonify({"erro": "Origem não autorizada para o cliente PDV local."}), 403
        fornecido = freq.cookies.get("pdv_local_session", "")
        if not secrets.compare_digest(fornecido, token_local):
            return jsonify({"erro": "Abra o cliente PDV local para iniciar uma sessão."}), 403
        return None

    @app.get("/")
    def index():
        resposta = make_response(render_template("pdv.html", modo="terminal", terminal=cfg["terminal_id"]))
        resposta.set_cookie(
            "pdv_local_session", token_local, httponly=True, secure=freq.is_secure,
            samesite="Strict", path="/", max_age=8 * 60 * 60,
        )
        return resposta

    @app.after_request
    def _cabecalhos_de_seguranca(resp):
        if resp.mimetype == "text/html":
            resp.headers["Content-Security-Policy"] = (
                "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
            )
            resp.headers["X-Content-Type-Options"] = "nosniff"
            resp.headers["Cache-Control"] = "no-cache"
        elif freq.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/produtos/consulta")
    def proxy_consulta_produto():
        """Consulta de produto/preço no servidor LAN, usando a sessão do terminal. Sem servidor, não há consulta
        (a venda em si continua possível porque a fila local guarda o que não puder ser enviado)."""
        url = f"{cfg['servidor_lan_url'].rstrip('/')}/api/produtos/consulta?{urlencode(freq.args)}"
        for tentativa in (1, 2):
            try:
                req = request.Request(url, headers={"Accept": "application/json", **sessao.cabecalhos()})
                with request.urlopen(req, timeout=3) as resp:
                    return jsonify(json.loads(resp.read().decode("utf-8")))
            except error.HTTPError as exc:
                if exc.code == 401 and tentativa == 1:
                    sessao.invalidar()      # token vencido: faz login de novo e tenta uma vez
                    continue
                try:
                    corpo = json.loads(exc.read().decode("utf-8"))
                except Exception:
                    corpo = {"erro": f"Servidor respondeu HTTP {exc.code}."}
                return jsonify(corpo), exc.code
            except Exception:
                break
        return jsonify({"erro": "Servidor LAN indisponível. A consulta de produtos exige conexão."}), 503

    @app.get("/api/pdv/status")
    def status_servidor():
        """Correção auditoria: o botão "Verificar Servidor LAN" enviava uma venda falsa ({ping:true}) para a
        fila/servidor a cada clique. Agora só consulta o /api/status do servidor."""
        try:
            url = f"{cfg['servidor_lan_url'].rstrip('/')}/api/status"
            with request.urlopen(url, timeout=2.5) as resp:
                return jsonify({"servidor_online": True, "resposta": json.loads(resp.read().decode("utf-8"))})
        except Exception:
            return jsonify({"servidor_online": False, "pendentes_fila": len(fila.pendentes())}), 200

    @app.get("/api/pdv/fila")
    def status_fila():
        return jsonify({"pendentes_fila": len(fila.pendentes()), "rejeitadas": fila.total_rejeitadas()})

    @app.get("/api/pdv/fila/recusadas")
    def listar_recusadas():
        return jsonify({"total_rejeitadas": fila.total_rejeitadas(), "recusadas": fila.rejeitadas()})

    @app.post("/api/pdv/finalizar")
    def proxy_finalizar():
        payload = freq.get_json(force=True, silent=True)
        if not isinstance(payload, dict):
            return jsonify({"erro": "O corpo da requisição deve ser um objeto JSON válido."}), 400
        payload["uuid_local"] = str(payload.get("uuid_local") or uuid.uuid4())
        payload.setdefault("terminal_id", cfg["terminal_id"])
        url = f"{cfg['servidor_lan_url'].rstrip('/')}/api/pdv/finalizar"
        try:
            req = request.Request(
                url,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json", **sessao.cabecalhos()},
                method="POST",
            )
            with request.urlopen(req, timeout=2.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                data["offline"] = False
                return jsonify(data), resp.status
        except error.HTTPError as exc:
            # Correção auditoria: recusa definitiva do servidor (4xx de dados) não deve virar "venda offline".
            if exc.code in (401, 403):
                sessao.invalidar()
            if exc.code not in CODIGOS_TEMPORARIOS and exc.code < 500:
                try:
                    corpo = json.loads(exc.read().decode("utf-8"))
                except Exception:
                    corpo = {"erro": f"Servidor recusou a venda (HTTP {exc.code})."}
                return jsonify(corpo), exc.code
            return _enfileirar_e_responder(payload)
        except Exception:
            return _enfileirar_e_responder(payload)

    def _enfileirar_e_responder(payload):
        fila.enfileirar(payload["uuid_local"], payload)
        return jsonify({
            "venda_id": payload["uuid_local"][:8],
            "uuid_local": payload["uuid_local"],
            "offline": True,
            "pendentes_fila": len(fila.pendentes()),
            "mensagem": "Servidor LAN sem resposta. Venda salva na fila local.",
        }), 202

    return app


if __name__ == "__main__":
    app = criar_cliente_pdv()

    def _interromper(signum, _frame):
        raise SystemExit(128 + int(signum))

    signal.signal(signal.SIGTERM, _interromper)
    signal.signal(signal.SIGINT, _interromper)
    try:
        app.run(host="127.0.0.1", port=8081, debug=False)
    finally:
        if not app.extensions["pdv_sync_shutdown"](timeout_seg=5.0):
            logger.warning("A sincronização do PDV ainda estava em andamento após o tempo de encerramento.")

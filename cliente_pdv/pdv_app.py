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
from cliente_pdv.gaveta import ControladorGaveta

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
        self.usuario_id: int | None = None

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
                dados = json.loads(resp.read().decode("utf-8"))
                self._token = dados.get("token")
                usuario = dados.get("usuario")
                if isinstance(usuario, dict) and usuario.get("id") is not None:
                    self.usuario_id = int(usuario["id"])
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
            conn.execute(
                """CREATE TABLE IF NOT EXISTS sessao_caixa_cache (
                    terminal_id TEXT NOT NULL,
                    login_terminal TEXT NOT NULL,
                    sessao_id INTEGER NOT NULL,
                    operador_id INTEGER NOT NULL,
                    atualizado_em TEXT NOT NULL,
                    PRIMARY KEY(terminal_id,login_terminal)
                )"""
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

    def salvar_sessao_caixa(self, terminal_id: str, login_terminal: str, sessao_id: int, operador_id: int) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """INSERT INTO sessao_caixa_cache(terminal_id,login_terminal,sessao_id,operador_id,atualizado_em)
                   VALUES (?,?,?,?,datetime('now','localtime'))
                   ON CONFLICT(terminal_id,login_terminal) DO UPDATE SET
                     sessao_id=excluded.sessao_id,operador_id=excluded.operador_id,atualizado_em=excluded.atualizado_em""",
                (str(terminal_id), str(login_terminal).lower(), int(sessao_id), int(operador_id)),
            )
            conn.commit()

    def obter_sessao_caixa(self, terminal_id: str, login_terminal: str) -> dict | None:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT sessao_id,operador_id,atualizado_em FROM sessao_caixa_cache WHERE terminal_id=? AND login_terminal=?",
                (str(terminal_id), str(login_terminal).lower()),
            ).fetchone()
        return dict(row) if row else None

    def limpar_sessao_caixa(self, terminal_id: str, login_terminal: str) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM sessao_caixa_cache WHERE terminal_id=? AND login_terminal=?",
                         (str(terminal_id), str(login_terminal).lower()))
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
        # Habilitar somente após confirmar modelo e conexão da impressora/gaveta.
        "gaveta": {"ativa": False, "modo": "tcp_raw", "host": "", "porta": 9100},
    }
    if not cfg_path.exists():
        cfg_path.write_text(json.dumps(cfg_padrao, indent=2, ensure_ascii=False), encoding="utf-8")
    _ajustar_permissao_local(cfg_path, 0o600)
    cfg = {**cfg_padrao, **json.loads(cfg_path.read_text(encoding="utf-8"))}
    gaveta_config = cfg.get("gaveta") if isinstance(cfg.get("gaveta"), dict) else {}
    cfg["gaveta"] = {**cfg_padrao["gaveta"], **gaveta_config}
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
    gaveta = ControladorGaveta(str(pasta_pdv / "fila_pdv.db"), cfg["gaveta"])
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
    app.extensions["pdv_gaveta"] = gaveta

    def _registrar_gaveta_por_pagamento(payload):
        pagamentos = payload.get("pagamentos")
        if not isinstance(pagamentos, list) or not pagamentos:
            return {"estado": "SEM_PAGAMENTOS", "eventos": []}
        normalizados = []
        for pg in pagamentos:
            if not isinstance(pg, dict):
                return {"estado": "PAGAMENTO_INVALIDO", "eventos": []}
            try:
                forma = str(pg.get("forma_pagamento") or "").strip().upper()
                valor_cent = int(round(float(pg.get("valor")) * 100))
            except (TypeError, ValueError, OverflowError):
                return {"estado": "PAGAMENTO_INVALIDO", "eventos": []}
            normalizados.append((forma, valor_cent))
        eventos = []
        base = str(payload["uuid_local"])
        for indice, _ in enumerate(sorted(normalizados), start=1):
            eventos.append(gaveta.abrir_uma_vez(f"{base}:pag:{indice}"))
        estados = {evento["estado"] for evento in eventos}
        if estados == {"DESATIVADA"}:
            estado = "DESATIVADA"
        elif estados == {"COMANDO_ENVIADO"}:
            estado = "COMANDO_ENVIADO"
        elif "RESULTADO_DESCONHECIDO" in estados:
            estado = "RESULTADO_DESCONHECIDO"
        else:
            estado = "PARCIAL"
        return {"estado": estado, "eventos": eventos}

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

    def _chamar_api_servidor(path: str, metodo: str = "GET", dados: dict | None = None, timeout: float = 3.0):
        url = f"{cfg['servidor_lan_url'].rstrip('/')}{path}"
        corpo = json.dumps(dados or {}, ensure_ascii=False).encode("utf-8") if metodo != "GET" else None
        headers = {"Accept": "application/json", **sessao.cabecalhos()}
        if corpo is not None:
            headers["Content-Type"] = "application/json"
        req = request.Request(url, data=corpo, headers=headers, method=metodo)
        with request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def _chamar_pagina_impressao(path: str):
        url = f"{cfg['servidor_lan_url'].rstrip('/')}{path}"
        req = request.Request(url, headers={"Accept": "text/html", **sessao.cabecalhos()}, method="GET")
        try:
            with request.urlopen(req, timeout=3.0) as resp:
                return resp.status, resp.read(), resp.headers.get("Content-Type", "text/html; charset=utf-8")
        except error.HTTPError as exc:
            return exc.code, exc.read(65536), exc.headers.get("Content-Type", "application/json; charset=utf-8")

    def _proxy_impressao(path: str):
        try:
            status, corpo, content_type = _chamar_pagina_impressao(path)
            if status != 200 or not content_type.lower().startswith("text/html"):
                try:
                    return jsonify(json.loads(corpo.decode("utf-8"))), status
                except Exception:
                    return jsonify({"erro": f"Não foi possível recuperar a página de impressão (HTTP {status})."}), status
            resposta = make_response(corpo.decode("utf-8"), status)
            resposta.headers["Content-Type"] = content_type
            resposta.headers["Cache-Control"] = "no-store"
            resposta.headers["X-Content-Type-Options"] = "nosniff"
            return resposta
        except Exception:
            logger.exception("Falha ao buscar documento imprimível no servidor central")
            return jsonify({"erro": "O servidor central está indisponível para impressão."}), 503

    @app.get("/api/caixa/sessoes/atual")
    def proxy_sessao_caixa_atual():
        terminal = cfg["terminal_id"]
        login = str(cfg.get("usuario_terminal") or "").lower()
        path = f"/api/caixa/sessoes/atual?{urlencode({'terminal_id': terminal})}"
        try:
            status, dados = _chamar_api_servidor(path)
            if status == 200:
                sessao_atual = dados.get("sessao") if isinstance(dados, dict) else None
                if sessao_atual:
                    sid = int(sessao_atual.get("sessao_caixa_id") or sessao_atual.get("id"))
                    operador = int(sessao_atual["operador_id"])
                    fila.salvar_sessao_caixa(terminal, login, sid, operador)
                    sessao_atual["id"] = sid
                    sessao_atual["sessao_caixa_id"] = sid
                else:
                    fila.limpar_sessao_caixa(terminal, login)
                return jsonify(dados)
        except error.HTTPError as exc:
            if exc.code in (401, 403, 404):
                try:
                    corpo = json.loads(exc.read(65536).decode("utf-8"))
                except Exception:
                    corpo = {"erro": f"Servidor respondeu HTTP {exc.code}."}
                return jsonify(corpo), exc.code
        except Exception:
            pass
        cache = fila.obter_sessao_caixa(terminal, login)
        if not cache:
            return jsonify({"sessao": None, "offline": True,
                            "erro": "Servidor indisponível e este terminal não tem sessão de caixa em cache."}), 503
        sessao_cache = {
            "id": int(cache["sessao_id"]), "sessao_caixa_id": int(cache["sessao_id"]),
            "terminal_id": terminal, "operador_id": int(cache["operador_id"]),
            "status": "ABERTA", "offline": True,
        }
        return jsonify({"sessao": sessao_cache, "offline": True})

    @app.post("/api/caixa/sessoes/abrir")
    def proxy_abrir_sessao_caixa():
        payload = freq.get_json(force=True, silent=True)
        if not isinstance(payload, dict):
            return jsonify({"erro": "O corpo da requisição deve ser um objeto JSON válido."}), 400
        payload["terminal_id"] = cfg["terminal_id"]
        try:
            status, dados = _chamar_api_servidor("/api/caixa/sessoes/abrir", "POST", payload)
            sid = int(dados.get("sessao_caixa_id") or dados.get("id"))
            fila.salvar_sessao_caixa(cfg["terminal_id"], str(cfg.get("usuario_terminal") or ""), sid, int(dados["operador_id"]))
            return jsonify(dados), status
        except error.HTTPError as exc:
            try:
                corpo = json.loads(exc.read(65536).decode("utf-8"))
            except Exception:
                corpo = {"erro": f"Servidor respondeu HTTP {exc.code}."}
            return jsonify(corpo), exc.code
        except Exception:
            return jsonify({"erro": "Não foi possível abrir o caixa sem comunicação com o servidor."}), 503

    @app.post("/api/caixa/sessoes/<int:sessao_id>/fechar")
    def proxy_fechar_sessao_caixa(sessao_id: int):
        payload = freq.get_json(force=True, silent=True)
        if not isinstance(payload, dict):
            return jsonify({"erro": "O corpo da requisição deve ser um objeto JSON válido."}), 400
        try:
            status, dados = _chamar_api_servidor(f"/api/caixa/sessoes/{sessao_id}/fechar", "POST", payload)
            fila.limpar_sessao_caixa(cfg["terminal_id"], str(cfg.get("usuario_terminal") or ""))
            return jsonify(dados), status
        except error.HTTPError as exc:
            try:
                corpo = json.loads(exc.read(65536).decode("utf-8"))
            except Exception:
                corpo = {"erro": f"Servidor respondeu HTTP {exc.code}."}
            return jsonify(corpo), exc.code
        except Exception:
            return jsonify({"erro": "Fechamento exige conexão com o servidor central."}), 503

    @app.get("/api/caixa/sessoes/<int:sessao_id>/relatorio/imprimir")
    def proxy_imprimir_relatorio_caixa(sessao_id: int):
        return _proxy_impressao(f"/api/caixa/sessoes/{sessao_id}/relatorio/imprimir")

    @app.get("/api/pdv/vendas/<int:venda_id>/recibo/imprimir")
    def proxy_imprimir_recibo(venda_id: int):
        return _proxy_impressao(f"/api/pdv/vendas/{venda_id}/recibo/imprimir")

    @app.post("/api/pdv/finalizar")
    def proxy_finalizar():
        payload = freq.get_json(force=True, silent=True)
        if not isinstance(payload, dict):
            return jsonify({"erro": "O corpo da requisição deve ser um objeto JSON válido."}), 400
        payload["uuid_local"] = str(payload.get("uuid_local") or uuid.uuid4())
        payload.setdefault("terminal_id", cfg["terminal_id"])
        if payload.get("sessao_caixa_id") is None:
            cache = fila.obter_sessao_caixa(cfg["terminal_id"], str(cfg.get("usuario_terminal") or ""))
            if not cache:
                return jsonify({"erro": "Abra uma sessão de caixa antes de iniciar vendas offline."}), 409
            payload["sessao_caixa_id"] = int(cache["sessao_id"])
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
                data["gaveta"] = _registrar_gaveta_por_pagamento(payload)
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
        evento_gaveta = _registrar_gaveta_por_pagamento(payload)
        return jsonify({
            "venda_id": payload["uuid_local"][:8],
            "uuid_local": payload["uuid_local"],
            "offline": True,
            "gaveta": evento_gaveta,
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

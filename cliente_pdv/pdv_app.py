import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from urllib import error, request
from flask import Flask, jsonify, render_template, request as freq
from urllib.parse import urlencode


def obter_pasta_pdv() -> Path:
    if os.name == "nt":
        # Correção auditoria: string com "\P" sem escape (SyntaxWarning); usa raw string.
        base = Path(os.environ.get("LOCALAPPDATA", r"C:\ProgramData")) / "SistemaIntegradoPDV"
    else:
        base = Path.home() / ".config" / "sistema-integrado-pdv"
    base.mkdir(parents=True, exist_ok=True)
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
                self.rejeitar(uuid_local, f"HTTP {exc.code}")
            except Exception:
                break
        return enviados


def criar_cliente_pdv(iniciar_sync: bool = True) -> Flask:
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
        try:
            cfg_path.chmod(0o600)  # o arquivo guarda a senha do terminal
        except OSError:
            pass
    cfg = {**cfg_padrao, **json.loads(cfg_path.read_text(encoding="utf-8"))}
    fila = FilaOfflineLocal(str(pasta_pdv / "fila_pdv.db"))
    sessao = SessaoServidor(cfg["servidor_lan_url"], cfg["usuario_terminal"], cfg["senha_terminal"], cfg["terminal_id"])

    app = Flask(
        __name__,
        template_folder=str(base_dir / "templates"),
        static_folder=str(base_dir / "static"),
    )

    def _sync_bg():
        while True:
            try:
                if fila.pendentes():
                    fila.sincronizar(cfg["servidor_lan_url"], sessao=sessao)
            except Exception:
                pass
            time.sleep(5)

    if iniciar_sync:
        threading.Thread(target=_sync_bg, daemon=True).start()

    @app.get("/")
    def index():
        return render_template("pdv.html", modo="terminal", terminal=cfg["terminal_id"])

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
    criar_cliente_pdv().run(host="127.0.0.1", port=8081, debug=False)

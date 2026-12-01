import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Any

from database.db_manager import DatabaseManager

FORMATO_DATA = "%Y-%m-%d %H:%M:%S"


class AutenticacaoErro(Exception):
    """Falha de login, sessão ou troca de senha. `status` é o código HTTP sugerido."""

    def __init__(self, mensagem: str, status: int = 401):
        super().__init__(mensagem)
        self.status = status


class ServicoAutenticacao:
    """
    Login por usuário/senha e sessões por token (Bearer).

    - Só o SHA-256 do token fica no banco; o token em si é mostrado uma única vez, no login.
    - A sessão expira por ociosidade (4 h sem uso) e pelo limite total (12 h).
    - 5 senhas erradas seguidas para o mesmo login bloqueiam novas tentativas por 15 min.
    """

    MAX_FALHAS = 5
    BLOQUEIO_MIN = 15
    OCIOSIDADE_HORAS = 4
    DURACAO_MAX_HORAS = 12
    SENHA_MIN_CARACTERES = 6
    _ATUALIZA_USO_A_CADA_SEG = 60

    _hash_dummy: tuple[str, str] | None = None

    def __init__(self, db: DatabaseManager):
        self.db = db

    @staticmethod
    def _agora() -> datetime:
        return datetime.now().replace(microsecond=0)

    @staticmethod
    def _hash_token(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @classmethod
    def _senha_dummy(cls) -> tuple[str, str]:
        # Usada quando o login não existe, para o tempo de resposta não revelar quais logins existem.
        if cls._hash_dummy is None:
            cls._hash_dummy = DatabaseManager.hash_secret("senha-dummy-inexistente")
        return cls._hash_dummy

    def nenhum_usuario(self) -> bool:
        with self.db.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0]) == 0

    # ------------------------------------------------------------------ login
    def login(self, login: Any, senha: Any, terminal_id: Any = None) -> dict[str, Any]:
        login_norm = str(login or "").strip().lower()[:100]
        senha_txt = str(senha or "")
        if not login_norm or not senha_txt:
            raise AutenticacaoErro("Informe login e senha.", 400)

        agora = self._agora()
        agora_txt = agora.strftime(FORMATO_DATA)

        with self.db.atomic_tx() as conn:
            tent = conn.execute(
                "SELECT falhas, bloqueado_ate FROM login_tentativas WHERE login = ?", (login_norm,)
            ).fetchone()
            if tent and tent["bloqueado_ate"] and tent["bloqueado_ate"] > agora_txt:
                raise AutenticacaoErro(
                    f"Muitas tentativas incorretas. Aguarde até {tent['bloqueado_ate']} para tentar de novo.", 429
                )

            user = conn.execute(
                "SELECT id, nome, login, perfil, senha_hash, salt, ativo FROM usuarios WHERE login = ?",
                (login_norm,),
            ).fetchone()

            if user:
                ok = DatabaseManager.verify_secret(senha_txt, user["senha_hash"], user["salt"])
            else:
                DatabaseManager.verify_secret(senha_txt, *self._senha_dummy())
                ok = False
            if ok and not bool(user["ativo"]):
                ok = False

            if not ok:
                # Ao atingir o limite, "falhas" volta a 0 junto com o bloqueio; depois que ele vence, recomeça do zero.
                falhas = (int(tent["falhas"]) if tent else 0) + 1
                bloqueado_ate = None
                if falhas >= self.MAX_FALHAS:
                    bloqueado_ate = (agora + timedelta(minutes=self.BLOQUEIO_MIN)).strftime(FORMATO_DATA)
                    falhas = 0
                conn.execute(
                    """
                    INSERT INTO login_tentativas (login, falhas, ultima_falha_em, bloqueado_ate)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(login) DO UPDATE SET
                        falhas = excluded.falhas,
                        ultima_falha_em = excluded.ultima_falha_em,
                        bloqueado_ate = excluded.bloqueado_ate
                    """,
                    (login_norm, falhas, agora_txt, bloqueado_ate),
                )
                # O erro é o mesmo para login inexistente, senha errada e usuário inativo.
                conn.commit()
                raise AutenticacaoErro("Login ou senha inválidos.", 401)

            conn.execute("DELETE FROM login_tentativas WHERE login = ?", (login_norm,))
            conn.execute("DELETE FROM sessoes WHERE expira_em <= ?", (agora_txt,))
            token = secrets.token_urlsafe(32)
            expira = (agora + timedelta(hours=self.DURACAO_MAX_HORAS)).strftime(FORMATO_DATA)
            conn.execute(
                """
                INSERT INTO sessoes (token_hash, usuario_id, terminal_id, criado_em, ultimo_uso_em, expira_em)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (self._hash_token(token), int(user["id"]), (str(terminal_id)[:60] if terminal_id else None),
                 agora_txt, agora_txt, expira),
            )

        return {
            "token": token,
            "tipo": "Bearer",
            "expira_em": expira,
            "usuario": {"id": int(user["id"]), "nome": user["nome"], "login": user["login"], "perfil": user["perfil"]},
        }

    # ----------------------------------------------------------------- sessão
    def validar_token(self, token: str | None) -> dict[str, Any] | None:
        if not token or len(token) > 200:
            return None
        agora = self._agora()
        agora_txt = agora.strftime(FORMATO_DATA)
        th = self._hash_token(token)
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT s.token_hash, s.ultimo_uso_em, s.expira_em,
                       u.id, u.nome, u.login, u.perfil, u.ativo
                FROM sessoes s JOIN usuarios u ON u.id = s.usuario_id
                WHERE s.token_hash = ?
                """,
                (th,),
            ).fetchone()
        if not row or not bool(row["ativo"]):
            return None

        ultimo_uso = datetime.strptime(row["ultimo_uso_em"], FORMATO_DATA)
        ocioso = agora - ultimo_uso > timedelta(hours=self.OCIOSIDADE_HORAS)
        if row["expira_em"] <= agora_txt or ocioso:
            with self.db.atomic_tx() as conn:
                conn.execute("DELETE FROM sessoes WHERE token_hash = ?", (th,))
            return None

        if (agora - ultimo_uso).total_seconds() >= self._ATUALIZA_USO_A_CADA_SEG:
            with self.db.atomic_tx() as conn:
                conn.execute("UPDATE sessoes SET ultimo_uso_em = ? WHERE token_hash = ?", (agora_txt, th))

        return {
            "id": int(row["id"]), "nome": row["nome"], "login": row["login"],
            "perfil": row["perfil"], "token_hash": th,
        }

    def logout(self, token_hash: str) -> None:
        with self.db.atomic_tx() as conn:
            conn.execute("DELETE FROM sessoes WHERE token_hash = ?", (token_hash,))

    def encerrar_sessoes_usuario(self, usuario_id: int, manter_token_hash: str | None = None) -> int:
        with self.db.atomic_tx() as conn:
            cur = conn.execute(
                "DELETE FROM sessoes WHERE usuario_id = ? AND token_hash <> ?",
                (int(usuario_id), manter_token_hash or ""),
            )
            return int(cur.rowcount)

    # ------------------------------------------------------------ troca de senha
    def trocar_senha(self, usuario_id: int, senha_atual: Any, nova_senha: Any, manter_token_hash: str | None = None) -> dict[str, Any]:
        atual = str(senha_atual or "")
        nova = str(nova_senha or "")
        if len(nova) < self.SENHA_MIN_CARACTERES:
            raise AutenticacaoErro(f"A nova senha deve ter pelo menos {self.SENHA_MIN_CARACTERES} caracteres.", 400)
        if nova == atual:
            raise AutenticacaoErro("A nova senha deve ser diferente da atual.", 400)

        with self.db.atomic_tx() as conn:
            user = conn.execute(
                "SELECT id, senha_hash, salt FROM usuarios WHERE id = ? AND ativo = 1", (int(usuario_id),)
            ).fetchone()
            if not user or not DatabaseManager.verify_secret(atual, user["senha_hash"], user["salt"]):
                raise AutenticacaoErro("Senha atual incorreta.", 403)
            novo_hash, novo_salt = DatabaseManager.hash_secret(nova)
            conn.execute(
                "UPDATE usuarios SET senha_hash = ?, salt = ? WHERE id = ?", (novo_hash, novo_salt, int(usuario_id))
            )
            # Outras sessões desse usuário (outros terminais) deixam de valer.
            cur = conn.execute(
                "DELETE FROM sessoes WHERE usuario_id = ? AND token_hash <> ?",
                (int(usuario_id), manter_token_hash or ""),
            )
        return {"status": "SENHA_ALTERADA", "sessoes_encerradas": int(cur.rowcount)}

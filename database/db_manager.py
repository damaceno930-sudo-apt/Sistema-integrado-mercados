import hashlib
import hmac
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path


class DatabaseManager:
    """Gerenciador SQLite 3 offline com WAL mode, foreign keys e PBKDF2."""

    def __init__(self, db_path: str, schema_path: str | None = None):
        self.db_path = str(db_path)
        self.schema_path = str(schema_path) if schema_path else None
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        return conn

    @contextmanager
    def connect(self):
        conn = self._get_conn()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def atomic_tx(self):
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self):
        self.aplicar_schema()

    def aplicar_schema(self) -> None:
        """Aplica o schema.sql (só CREATE ... IF NOT EXISTS, pode rodar de novo sem risco).
        Também é chamado depois de restaurar um backup feito por versão anterior, que não tem as tabelas novas."""
        if self.schema_path and Path(self.schema_path).exists():
            sql = Path(self.schema_path).read_text(encoding="utf-8")
            with self.atomic_tx() as conn:
                conn.executescript(sql)

    @staticmethod
    def hash_secret(secret: str, salt: str | None = None) -> tuple[str, str]:
        salt_hex = salt or os.urandom(16).hex()
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            secret.encode("utf-8"),
            salt_hex.encode("utf-8"),
            100_000,
        )
        return dk.hex(), salt_hex

    @classmethod
    def verify_secret(cls, secret: str, expected_hash: str | None, salt: str | None) -> bool:
        if not expected_hash or not salt:
            return False
        calculado, _ = cls.hash_secret(secret, salt)
        # Correção auditoria: hashlib não tem compare_digest (AttributeError); o correto é hmac.compare_digest.
        return hmac.compare_digest(calculado, expected_hash)

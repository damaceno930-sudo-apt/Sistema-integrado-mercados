"""Acionamento local de gaveta via impressora ESC/POS.

O protocolo e a conexão devem ser confirmados para o modelo instalado. O adaptador
não afirma que a gaveta abriu: registra somente o envio/tentativa do pulso.
"""
from __future__ import annotations

import os
import re
import socket
import sqlite3
from pathlib import Path
from typing import Any, Callable


class ControladorGaveta:
    def __init__(self, db_path: str, config: dict[str, Any] | None = None,
                 sender: Callable[[bytes, dict[str, Any]], None] | None = None):
        self.db_path = str(db_path)
        self.config = dict(config or {})
        self.sender = sender or self._enviar
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS eventos_gaveta (
                evento_id TEXT PRIMARY KEY,
                estado TEXT NOT NULL,
                detalhe TEXT,
                criado_em TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                atualizado_em TEXT NOT NULL DEFAULT (datetime('now','localtime'))
            )""")
            conn.commit()

    def _comando(self) -> bytes:
        try:
            pino = int(self.config.get("pino", 0))
            ligado_ms = int(self.config.get("pulso_ligado_ms", 100))
            desligado_ms = int(self.config.get("pulso_desligado_ms", 100))
        except (TypeError, ValueError) as exc:
            raise ValueError("Configuração de pulso da gaveta inválida.") from exc
        if pino not in (0, 1) or not 1 <= ligado_ms <= 510 or not 1 <= desligado_ms <= 510:
            raise ValueError("Pino ou duração de pulso ESC/POS fora do intervalo permitido.")
        # ESC p m t1 t2: t1/t2 são unidades de 2 ms em ESC/POS.
        ligado = min(255, max(1, round(ligado_ms / 2)))
        desligado = min(255, max(1, round(desligado_ms / 2)))
        return bytes((0x1B, 0x70, pino, ligado, desligado))

    def _enviar(self, comando: bytes, config: dict[str, Any]) -> None:
        modo = str(config.get("modo") or "").lower()
        timeout = float(config.get("timeout_seg", 2.0))
        if not 0.1 <= timeout <= 10:
            raise ValueError("Timeout da impressora deve ficar entre 0,1 e 10 segundos.")
        if modo == "tcp_raw":
            host = str(config.get("host") or "").strip()
            try:
                porta = int(config.get("porta", 9100))
            except (TypeError, ValueError) as exc:
                raise ValueError("Porta TCP da impressora inválida.") from exc
            if not host or not 1 <= porta <= 65535:
                raise ValueError("Configure host e porta válidos para a impressora.")
            with socket.create_connection((host, porta), timeout=timeout) as sock:
                sock.settimeout(timeout)
                sock.sendall(comando)
            return
        if modo == "device_raw":
            device = str(config.get("dispositivo") or "")
            if not re.fullmatch(r"/dev/usb/lp[0-9]+", device):
                raise ValueError("Dispositivo local deve ser uma impressora USB em /dev/usb/lpN.")
            flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(device, flags)
            try:
                with os.fdopen(fd, "wb", closefd=False) as stream:
                    stream.write(comando)
                    stream.flush()
            finally:
                os.close(fd)
            return
        raise ValueError("Modo de impressora não suportado; use tcp_raw ou device_raw.")

    def abrir_uma_vez(self, evento_id: str) -> dict[str, str]:
        chave = str(evento_id or "").strip()
        if not chave or len(chave) > 128:
            return {"estado": "ERRO", "detalhe": "Identificador do evento inválido."}
        ativo = self.config.get("ativa") is True
        with sqlite3.connect(self.db_path, timeout=5) as conn:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                "INSERT OR IGNORE INTO eventos_gaveta(evento_id,estado) VALUES (?,?)",
                (chave, "INICIANDO" if ativo else "DESATIVADA"),
            )
            if cursor.rowcount == 0:
                row = conn.execute("SELECT estado,detalhe FROM eventos_gaveta WHERE evento_id=?", (chave,)).fetchone()
                conn.commit()
                return {"estado": row[0], "detalhe": row[1] or "Evento já processado; não será repetido."}
            conn.commit()
        if not ativo:
            return {"estado": "DESATIVADA", "detalhe": "Configure e valide a impressora/gaveta para habilitar o acionamento."}
        try:
            self.sender(self._comando(), self.config)
        except Exception as exc:
            detalhe = f"Resultado desconhecido; não repetir automaticamente ({type(exc).__name__})."
            estado = "RESULTADO_DESCONHECIDO"
        else:
            detalhe = "Pulso ESC/POS enviado; abertura física não confirmada pelo equipamento."
            estado = "COMANDO_ENVIADO"
        with sqlite3.connect(self.db_path, timeout=5) as conn:
            conn.execute(
                "UPDATE eventos_gaveta SET estado=?,detalhe=?,atualizado_em=datetime('now','localtime') WHERE evento_id=?",
                (estado, detalhe, chave),
            )
            conn.commit()
        return {"estado": estado, "detalhe": detalhe}

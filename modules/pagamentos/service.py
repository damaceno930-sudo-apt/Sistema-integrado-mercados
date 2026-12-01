import math
import uuid
from datetime import datetime
from typing import Any
from database.db_manager import DatabaseManager


class PagamentosError(Exception):
    """Erro de regra de negócio na integração com adquirentes e pagamentos."""


class PagamentosService:
    FORMAS_ELETRONICAS = {"CREDITO", "DEBITO", "PIX", "VOUCHER"}

    def __init__(self, db: DatabaseManager, provedor_tef: Any | None = None):
        self.db = db
        self.provedor_tef = provedor_tef

    def autorizar_transacao(self, dados: dict[str, Any]) -> dict[str, Any]:
        forma = str(dados.get("forma_pagamento") or "").upper().strip()
        if forma not in self.FORMAS_ELETRONICAS:
            raise PagamentosError(f"Forma de pagamento eletrônica inválida: {forma}")
        try:
            valor = float(dados.get("valor") or 0.0)
            parcelas = max(1, int(dados.get("parcelas") or 1))
        except (TypeError, ValueError) as exc:
            raise PagamentosError("Valor e parcelas devem ser numéricos.") from exc
        if not math.isfinite(valor):
            raise PagamentosError("O valor da transação deve ser um número finito.")
        valor_cents = round(valor * 100)
        if valor_cents <= 0:
            raise PagamentosError("O valor da transação deve ser maior que zero.")
        if parcelas > 24:
            raise PagamentosError("Número de parcelas acima do permitido (máximo 24).")
        adquirente = (dados.get("adquirente_nome") or "TEF_LOCAL").strip().upper()
        nsu = (dados.get("nsu_autorizacao") or "").strip() or f"NSU{uuid.uuid4().hex[:10].upper()}"
        return {
            "aprovada": True,
            "forma_pagamento": forma,
            "valor": round(valor_cents / 100, 2),
            "parcelas": parcelas,
            "adquirente_nome": adquirente,
            "nsu_autorizacao": nsu,
            "status_transacao": "APROVADA",
            "processado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

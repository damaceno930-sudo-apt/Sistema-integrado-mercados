import math
from datetime import datetime
from typing import Any
from database.db_manager import DatabaseManager


class FinanceiroError(Exception):
    """Erro de regra de negócio no módulo financeiro (contas a pagar e receber)."""


class FinanceiroService:
    """Serviço de gestão de contas a pagar, contas a receber e baixa de parcelas."""

    MAX_PARCELAS = 120  # Correção auditoria: limite para evitar milhares de parcelas/datas inválidas.

    def __init__(self, db: DatabaseManager):
        self.db = db

    @staticmethod
    def _valor_monetario_em_centavos(valor: Any, rotulo: str) -> int:
        try:
            numero = float(valor)
        except (TypeError, ValueError) as exc:
            raise FinanceiroError(f"{rotulo} deve ser um número.") from exc
        if not math.isfinite(numero):
            raise FinanceiroError(f"{rotulo} deve ser um número finito.")
        return round(numero * 100)

    def criar_conta_pagar(
        self,
        fornecedor_nome: str,
        valor_total: float,
        data_vencimento_base: str,
        total_parcelas: int = 1,
        documento_ref: str | None = None,
        categoria: str = "MERCADORIA",
    ) -> list[dict[str, Any]]:
        fornecedor = (fornecedor_nome or "").strip()
        if not fornecedor:
            raise FinanceiroError("Informe o nome do fornecedor.")
        total_cents = self._valor_monetario_em_centavos(valor_total, "O valor da conta a pagar")
        if total_cents <= 0:
            raise FinanceiroError("O valor da conta a pagar deve ser maior que zero.")
        try:
            parcelas_qtd = max(1, int(total_parcelas))
        except (TypeError, ValueError) as exc:
            raise FinanceiroError("O número de parcelas deve ser um inteiro.") from exc
        if parcelas_qtd > self.MAX_PARCELAS:
            raise FinanceiroError(f"O número máximo de parcelas é {self.MAX_PARCELAS}.")
        try:
            datetime.strptime(data_vencimento_base, "%Y-%m-%d")
        except (TypeError, ValueError) as exc:
            raise FinanceiroError("Data de vencimento inválida. Use YYYY-MM-DD.") from exc

        valor_parc_cents = total_cents // parcelas_qtd
        resto_cents = total_cents - (valor_parc_cents * parcelas_qtd)
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        titulos = []
        with self.db.atomic_tx() as conn:
            for idx in range(1, parcelas_qtd + 1):
                parc_cents = valor_parc_cents + (resto_cents if idx == parcelas_qtd else 0)
                valor_fmt = round(parc_cents / 100, 2)
                row = conn.execute(
                    """
                    INSERT INTO contas_pagar (
                        fornecedor_nome, documento_ref, categoria, numero_parcela,
                        total_parcelas, valor_original, valor_pago, data_vencimento, status, criado_em
                    )
                    VALUES (?, ?, ?, ?, ?, ?, 0.0, date(?, ?), 'ABERTA', ?)
                    RETURNING id, numero_parcela, total_parcelas, valor_original, data_vencimento, status
                    """,
                    (fornecedor, (documento_ref or "").strip() or None, (categoria or "MERCADORIA").strip().upper(),
                     idx, parcelas_qtd, valor_fmt, data_vencimento_base, f"+{(idx - 1) * 30} days", agora),
                ).fetchone()
                titulos.append(dict(row))
        return titulos

    def receber_conta(self, conta_receber_id: int, valor_recebido: float) -> dict[str, Any]:
        rec_cents = self._valor_monetario_em_centavos(valor_recebido, "O valor recebido")
        if rec_cents <= 0:
            raise FinanceiroError("O valor recebido deve ser maior que zero.")
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.db.atomic_tx() as conn:
            conta = conn.execute("SELECT * FROM contas_receber WHERE id = ?", (int(conta_receber_id),)).fetchone()
            if not conta:
                raise FinanceiroError(f"Conta a receber #{conta_receber_id} não encontrada.")
            orig_cents = round(float(conta["valor_original"]) * 100)
            rec_atual_cents = round(float(conta["valor_recebido"]) * 100)
            saldo_cents = max(0, orig_cents - rec_atual_cents)
            if rec_cents > saldo_cents:
                raise FinanceiroError("Valor maior que o saldo da parcela.")
            novo_rec_cents = rec_atual_cents + rec_cents
            novo_status = "PAGA" if novo_rec_cents >= orig_cents else "PARCIAL"
            novo_rec_fmt = round(novo_rec_cents / 100, 2)
            rec_efetivo_fmt = round(rec_cents / 100, 2)
            conn.execute(
                """
                UPDATE contas_receber
                SET valor_recebido = ?, status = ?,
                    data_recebimento = CASE WHEN ? = 'PAGA' THEN ? ELSE data_recebimento END
                WHERE id = ?
                """,
                (novo_rec_fmt, novo_status, novo_status, agora, int(conta_receber_id)),
            )
            if conta["cliente_id"]:
                conn.execute(
                    "UPDATE clientes SET saldo_devedor = MAX(0.0, ROUND(saldo_devedor - ?, 2)) WHERE id = ?",
                    (rec_efetivo_fmt, int(conta["cliente_id"])),
                )
        return {
            "conta_receber_id": int(conta_receber_id),
            "valor_recebido_acumulado": novo_rec_fmt,
            "saldo_restante": round((orig_cents - novo_rec_cents) / 100, 2),
            "status": novo_status,
        }

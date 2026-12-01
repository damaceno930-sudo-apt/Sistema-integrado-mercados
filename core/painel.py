from datetime import datetime
from typing import Any

from database.db_manager import DatabaseManager


class ServicoPainel:
    """Indicadores da Área de Trabalho (ERP): vendas do dia, cupons, ticket médio e estoque crítico."""

    LIMITE_ESTOQUE_CRITICO = 10

    def __init__(self, db: DatabaseManager):
        self.db = db

    def resumo(self, data: str | None = None) -> dict[str, Any]:
        dia = data or datetime.now().strftime("%Y-%m-%d")
        with self.db.connect() as conn:
            venda = conn.execute(
                """
                SELECT COUNT(*) AS qtd, COALESCE(SUM(total_liquido), 0) AS total
                FROM vendas
                WHERE status = 'FINALIZADA' AND substr(criado_em, 1, 10) = ?
                """,
                (dia,),
            ).fetchone()
            total_criticos = conn.execute(
                "SELECT COUNT(*) FROM produtos WHERE ativo = 1 AND estoque_atual <= estoque_minimo"
            ).fetchone()[0]
            criticos = conn.execute(
                """
                SELECT codigo_interno, ean_gtin, descricao, unidade, estoque_atual, estoque_minimo
                FROM produtos
                WHERE ativo = 1 AND estoque_atual <= estoque_minimo
                ORDER BY (estoque_atual - estoque_minimo) ASC, descricao ASC
                LIMIT ?
                """,
                (self.LIMITE_ESTOQUE_CRITICO,),
            ).fetchall()

        cupons = int(venda["qtd"])
        vendas_cent = round(float(venda["total"]) * 100)
        return {
            "data": dia,
            "vendas_dia_cent": vendas_cent,
            "cupons_emitidos": cupons,
            "ticket_medio_cent": round(vendas_cent / cupons) if cupons else 0,
            "total_estoque_critico": int(total_criticos),
            "estoque_critico": [
                {
                    "codigo": r["codigo_interno"],
                    "ean": r["ean_gtin"],
                    "descricao": r["descricao"],
                    "unidade": r["unidade"],
                    "saldo": round(float(r["estoque_atual"]), 3),
                    "minimo": round(float(r["estoque_minimo"]), 3),
                }
                for r in criticos
            ],
        }

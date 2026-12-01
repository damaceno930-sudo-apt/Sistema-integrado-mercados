import math
import sqlite3
from datetime import datetime
from typing import Any
from database.db_manager import DatabaseManager


class CadastrosError(Exception):
    """Erro de regra de negócio no módulo de cadastros."""


class CadastrosService:
    """Serviço de cadastro de produtos, listas de preço, vendedores e usuários."""

    def __init__(self, db: DatabaseManager):
        self.db = db

    _CAMPOS_CONSULTA = (
        "id, codigo_interno, ean_gtin, descricao, unidade, preco_venda, estoque_atual, permite_fracionado"
    )

    @classmethod
    def _produto_para_consulta(cls, r) -> dict[str, Any]:
        return {
            "id": int(r["id"]),
            "codigo_interno": r["codigo_interno"],
            "ean_gtin": r["ean_gtin"],
            "descricao": r["descricao"],
            "unidade": r["unidade"],
            "preco_venda": round(float(r["preco_venda"]), 2),
            "estoque_atual": round(float(r["estoque_atual"]), 3),
            "permite_fracionado": bool(r["permite_fracionado"]),
        }

    def consultar_produto(self, codigo: str, balanca: bool = False) -> dict[str, Any] | None:
        """Busca um produto ATIVO pelo EAN ou pelo código interno. Para etiqueta de balança (balanca=True)
        o código interno é comparado sem zeros à esquerda ("001000" == "1000")."""
        cod = (codigo or "").strip()
        if not cod or len(cod) > 30:
            return None
        with self.db.connect() as conn:
            if balanca:
                sem_zeros = cod.lstrip("0") or "0"
                row = conn.execute(
                    f"SELECT {self._CAMPOS_CONSULTA} FROM produtos WHERE ativo = 1 "
                    "AND (ltrim(codigo_interno, '0') = ? OR codigo_interno = ?) LIMIT 1",
                    (sem_zeros, cod),
                ).fetchone()
            else:
                row = conn.execute(
                    f"SELECT {self._CAMPOS_CONSULTA} FROM produtos WHERE ativo = 1 "
                    "AND (ean_gtin = ? OR codigo_interno = ?) LIMIT 1",
                    (cod, cod),
                ).fetchone()
        return self._produto_para_consulta(row) if row else None

    def buscar_produtos(self, termo: str, limite: int = 10) -> list[dict[str, Any]]:
        """Busca por parte do nome (mínimo 2 letras), só produtos ativos."""
        t = (termo or "").strip()
        if len(t) < 2:
            raise CadastrosError("Digite pelo menos 2 letras para buscar pelo nome.")
        escapado = t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT {self._CAMPOS_CONSULTA} FROM produtos WHERE ativo = 1 "
                "AND descricao LIKE ? ESCAPE '\\' ORDER BY descricao LIMIT ?",
                (f"%{escapado}%", max(1, min(int(limite), 25))),
            ).fetchall()
        return [self._produto_para_consulta(r) for r in rows]

    def cadastrar_produto(self, dados: dict[str, Any]) -> dict[str, Any]:
        codigo_interno = (dados.get("codigo_interno") or "").strip()
        descricao = (dados.get("descricao") or "").strip()
        if not codigo_interno or not descricao:
            raise CadastrosError("Código interno e descrição são obrigatórios.")
        # Correção auditoria: EAN só com dígitos (igual à importação CSV), senão o mesmo EAN passava como "diferente".
        ean_gtin = "".join(ch for ch in str(dados.get("ean_gtin") or "") if ch.isdigit()) or None
        unidade = (dados.get("unidade") or "UN").strip().upper()
        ncm = (dados.get("ncm") or "00000000").strip()
        cfop_padrao = (dados.get("cfop_padrao") or "5102").strip()
        try:
            preco_custo = float(dados.get("preco_custo") or 0.0)
            preco_venda = float(dados.get("preco_venda") or 0.0)
            estoque_inicial = float(dados.get("estoque_inicial") or 0.0)
        except (TypeError, ValueError) as exc:
            raise CadastrosError("Preços e estoque inicial devem ser números.") from exc
        if not all(math.isfinite(v) for v in (preco_custo, preco_venda, estoque_inicial)):
            raise CadastrosError("Preços e estoque inicial devem ser números finitos.")
        preco_custo = round(max(0.0, preco_custo), 4)
        preco_venda = round(max(0.0, preco_venda), 2)
        estoque_inicial = round(max(0.0, estoque_inicial), 4)
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.db.atomic_tx() as conn:
            # Correção auditoria: código/EAN repetido gerava IntegrityError (HTTP 500); agora é erro de negócio.
            if conn.execute("SELECT 1 FROM produtos WHERE codigo_interno = ?", (codigo_interno,)).fetchone():
                raise CadastrosError(f"Já existe um produto com o código interno '{codigo_interno}'.")
            if ean_gtin and conn.execute("SELECT 1 FROM produtos WHERE ean_gtin = ?", (ean_gtin,)).fetchone():
                raise CadastrosError(f"Já existe um produto com o EAN/GTIN {ean_gtin}.")
            try:
                cur = conn.execute(
                    """
                    INSERT INTO produtos (
                        codigo_interno, ean_gtin, descricao, unidade, ncm, cfop_padrao,
                        preco_custo, preco_venda, estoque_atual, ativo, atualizado_em
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (codigo_interno, ean_gtin, descricao, unidade, ncm, cfop_padrao,
                     preco_custo, preco_venda, estoque_inicial, agora),
                )
            except sqlite3.IntegrityError as exc:
                raise CadastrosError(f"Não foi possível cadastrar o produto: {exc}") from exc
            produto_id = int(cur.lastrowid)
            if estoque_inicial > 0:
                conn.execute(
                    """
                    INSERT INTO estoque_kardex
                        (produto_id, tipo_movimento, quantidade, custo_unitario, saldo_apos, referencia_tipo, referencia_id, observacao, criado_em)
                    VALUES (?, 'ENTRADA_COMPRA', ?, ?, ?, 'CADASTRO', ?, 'Saldo inicial no cadastro', ?)
                    """,
                    (produto_id, estoque_inicial, preco_custo, estoque_inicial, produto_id, agora),
                )
        return {"id": produto_id, "codigo_interno": codigo_interno, "descricao": descricao, "preco_venda": preco_venda}

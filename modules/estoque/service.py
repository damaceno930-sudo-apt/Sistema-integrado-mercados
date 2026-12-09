"""Ciclo transacional de contagens físicas incrementais."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from database.db_manager import DatabaseManager


class InventarioError(Exception):
    pass


class InventarioConflict(InventarioError):
    pass


class InventarioService:
    def __init__(self, db: DatabaseManager):
        self.db = db

    @staticmethod
    def _agora() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _quantidade(valor: Any) -> float:
        try:
            n = float(valor)
        except (TypeError, ValueError) as exc:
            raise InventarioError("Quantidade contada deve ser numérica.") from exc
        if not math.isfinite(n) or n < 0:
            raise InventarioError("Quantidade contada deve ser finita e não negativa.")
        return n

    def abrir(self, ator_id: int, observacao: str = "") -> dict[str, Any]:
        agora = self._agora()
        with self.db.atomic_tx() as conn:
            cur = conn.execute("INSERT INTO inventario_contagens(estado,ator_id,aberta_em,observacao) VALUES('ABERTA',?,?,?)",
                               (int(ator_id), agora, str(observacao or "").strip()))
            return {"id": int(cur.lastrowid), "estado": "ABERTA", "ator_id": int(ator_id), "aberta_em": agora}

    def registrar_item(self, contagem_id: int, ator_id: int, produto_id: int, quantidade_contada: Any) -> dict[str, Any]:
        contado = self._quantidade(quantidade_contada)
        with self.db.atomic_tx() as conn:
            cab = conn.execute("SELECT estado FROM inventario_contagens WHERE id=?", (int(contagem_id),)).fetchone()
            if not cab:
                raise InventarioError("Contagem não encontrada.")
            if cab["estado"] != "ABERTA":
                raise InventarioConflict("Contagem não está aberta.")
            prod = conn.execute("SELECT id,estoque_atual,controla_lote_validade FROM produtos WHERE id=? AND ativo=1", (int(produto_id),)).fetchone()
            if not prod:
                raise InventarioError("Produto não encontrado ou inativo.")
            if prod["controla_lote_validade"]:
                raise InventarioError("Produto controlado por lote/validade: contagem por lote não suportada; ajuste agregado bloqueado.")
            saldo = float(prod["estoque_atual"])
            conn.execute("""INSERT INTO inventario_contagem_itens(contagem_id,produto_id,saldo_snapshot,quantidade_contada,contado_por,contado_em)
                            VALUES(?,?,?,?,?,?) ON CONFLICT(contagem_id,produto_id) DO UPDATE SET
                            saldo_snapshot=excluded.saldo_snapshot,quantidade_contada=excluded.quantidade_contada,
                            contado_por=excluded.contado_por,contado_em=excluded.contado_em""",
                         (int(contagem_id), int(produto_id), saldo, contado, int(ator_id), self._agora()))
            return {"contagem_id": int(contagem_id), "produto_id": int(produto_id), "saldo_snapshot": saldo,
                    "quantidade_contada": contado, "diferenca": contado - saldo}

    def obter(self, contagem_id: int) -> dict[str, Any]:
        with self.db.connect() as conn:
            cab = conn.execute("SELECT * FROM inventario_contagens WHERE id=?", (int(contagem_id),)).fetchone()
            if not cab:
                raise InventarioError("Contagem não encontrada.")
            linhas = conn.execute("""SELECT i.*,p.codigo_interno,p.descricao,p.unidade,
                (i.quantidade_contada-i.saldo_snapshot) AS diferenca FROM inventario_contagem_itens i
                JOIN produtos p ON p.id=i.produto_id WHERE i.contagem_id=? ORDER BY p.descricao""", (int(contagem_id),)).fetchall()
            return {"contagem": dict(cab), "itens": [dict(x) for x in linhas]}

    def aplicar(self, contagem_id: int, ator_id: int, pin_gerente: str | None = None, motivo: str | None = None) -> dict[str, Any]:
        agora = self._agora()
        with self.db.atomic_tx() as conn:
            cab = conn.execute("SELECT * FROM inventario_contagens WHERE id=?", (int(contagem_id),)).fetchone()
            if not cab:
                raise InventarioError("Contagem não encontrada.")
            if cab["estado"] == "APLICADA":
                return {"contagem_id": int(contagem_id), "estado": "APLICADA", "duplicada": True}
            if cab["estado"] != "ABERTA":
                raise InventarioConflict("Estado de contagem inválido.")
            itens = conn.execute("SELECT * FROM inventario_contagem_itens WHERE contagem_id=? ORDER BY produto_id", (int(contagem_id),)).fetchall()
            if not itens:
                raise InventarioError("A contagem não possui itens.")
            divergentes = []
            for item in itens:
                prod = conn.execute("SELECT estoque_atual,preco_custo,controla_lote_validade FROM produtos WHERE id=?", (item["produto_id"],)).fetchone()
                if not prod:
                    raise InventarioConflict("Produto removido durante a contagem.")
                if prod["controla_lote_validade"]:
                    raise InventarioError("Produto controlado por lote/validade: ajuste agregado bloqueado.")
                saldo = float(prod["estoque_atual"])
                if not math.isclose(saldo, float(item["saldo_snapshot"]), rel_tol=0, abs_tol=1e-9):
                    raise InventarioConflict(f"Saldo do produto {item['produto_id']} mudou desde o snapshot; recontagem necessária.")
                if not math.isclose(float(item["quantidade_contada"]), saldo, rel_tol=0, abs_tol=1e-9):
                    divergentes.append((item, prod, saldo))
            if divergentes:
                justificativa = str(motivo or "").strip()
                if not pin_gerente or not justificativa:
                    raise InventarioError("Divergência exige PIN gerencial e motivo.")
                auths = conn.execute("SELECT id,pin_gerente_hash,pin_gerente_salt FROM usuarios WHERE ativo=1 AND UPPER(perfil) IN ('ADMIN','GERENTE') AND pin_gerente_hash IS NOT NULL").fetchall()
                autorizador = next((int(a["id"]) for a in auths if self.db.verify_secret(str(pin_gerente), a["pin_gerente_hash"], a["pin_gerente_salt"])), None)
                if autorizador is None:
                    raise InventarioError("PIN de administrador/gerente inválido.")
            else:
                justificativa, autorizador = str(motivo or "").strip(), None
            for item, prod, saldo in divergentes:
                contado = float(item["quantidade_contada"])
                delta = contado - saldo
                # Condição explícita também protege contra alterações concorrentes inesperadas.
                cur = conn.execute("UPDATE produtos SET estoque_atual=?,atualizado_em=? WHERE id=? AND estoque_atual=?",
                                   (contado, agora, int(item["produto_id"]), saldo))
                if cur.rowcount != 1:
                    raise InventarioConflict("Saldo alterado durante aplicação; recontagem necessária.")
                conn.execute("""INSERT INTO estoque_kardex(produto_id,tipo_movimento,quantidade,custo_unitario,saldo_apos,
                    referencia_tipo,referencia_id,observacao,criado_em) VALUES(?,'AJUSTE_INVENTARIO',?,?,?,?,?,?,?)""",
                    (int(item["produto_id"]), delta, float(prod["preco_custo"] or 0), contado, "INVENTARIO", int(contagem_id),
                     f"Contagem #{contagem_id}: {justificativa}".strip(), agora))
            conn.execute("UPDATE inventario_contagens SET estado='APLICADA',aplicada_em=?,aplicada_por=?,autorizador_id=?,motivo_aplicacao=? WHERE id=? AND estado='ABERTA'",
                         (agora, int(ator_id), autorizador, justificativa, int(contagem_id)))
            return {"contagem_id": int(contagem_id), "estado": "APLICADA", "duplicada": False,
                    "itens_ajustados": len(divergentes)}

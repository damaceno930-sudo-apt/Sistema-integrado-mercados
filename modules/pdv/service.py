"""Finalização transacional de vendas do PDV."""
from datetime import datetime
import math
import re
import sqlite3
from database.db_manager import DatabaseManager


class PdvError(Exception):
    pass


class PdvService:
    FORMAS_PAGAMENTO = {"DINHEIRO"}

    def __init__(self, db: DatabaseManager):
        self.db = db

    def finalizar_venda(self, usuario_id: int, dados: dict) -> dict:
        uuid_local = str(dados.get("uuid_local") or "").strip()
        terminal = str(dados.get("terminal_id") or "CAIXA-01").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", terminal):
            raise PdvError("Identificação do terminal inválida.")
        if not re.fullmatch(r"[A-Za-z0-9-]{16,64}", uuid_local):
            raise PdvError("Identificador único da venda inválido.")
        itens = dados.get("itens")
        pagamentos = dados.get("pagamentos")
        if not isinstance(itens, list) or not itens:
            raise PdvError("A venda precisa conter ao menos um item.")
        if not isinstance(pagamentos, list) or not pagamentos:
            raise PdvError("Informe ao menos uma forma de pagamento.")

        desconto_pct = self._numero(dados.get("desconto_percentual", 0), "Desconto")
        if desconto_pct < 0 or desconto_pct >= 100:
            raise PdvError("Percentual de desconto inválido.")
        troco = self._numero(dados.get("troco", 0), "Troco")
        if troco < 0:
            raise PdvError("Troco não pode ser negativo.")

        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.db.atomic_tx() as conn:
            existente = conn.execute("SELECT id,total_liquido FROM vendas WHERE uuid_local=?", (uuid_local,)).fetchone()
            if existente:
                return {"venda_id": int(existente["id"]), "total": round(float(existente["total_liquido"]), 2), "duplicada": True}

            vendedor = conn.execute(
                "SELECT id, desconto_max_percentual FROM vendedores WHERE usuario_id=? AND ativo=1 ORDER BY id LIMIT 1",
                (int(usuario_id),),
            ).fetchone()
            limite = float(vendedor["desconto_max_percentual"]) if vendedor else 0.0
            if desconto_pct > limite + 1e-9:
                raise PdvError(f"Desconto de {desconto_pct:g}% excede o limite individual do vendedor ({limite:g}%).")

            itens_calculados = []
            subtotal_cent = 0
            for item in itens:
                if not isinstance(item, dict):
                    raise PdvError("Item da venda inválido.")
                try:
                    produto_id = int(item.get("produto_id"))
                    qtd = self._numero(item.get("quantidade"), "Quantidade")
                except (TypeError, ValueError):
                    raise PdvError("Produto ou quantidade inválidos.")
                if qtd <= 0 or qtd > 9999:
                    raise PdvError("Quantidade fora do intervalo permitido.")
                produto = conn.execute(
                    "SELECT id, descricao, unidade, preco_venda, estoque_atual, permite_fracionado FROM produtos WHERE id=? AND ativo=1",
                    (produto_id,),
                ).fetchone()
                if not produto:
                    raise PdvError(f"Produto #{produto_id} não encontrado ou inativo.")
                if not bool(produto["permite_fracionado"]) and abs(qtd - round(qtd)) > 1e-9:
                    raise PdvError(f"O produto {produto['descricao']} não permite quantidade fracionada.")
                estoque = float(produto["estoque_atual"])
                if qtd > estoque + 1e-9:
                    raise PdvError(f"Estoque insuficiente para {produto['descricao']}. Disponível: {estoque:g}.")
                preco_cent = int(round(float(produto["preco_venda"]) * 100))
                if preco_cent < 0:
                    raise PdvError(f"Preço inválido para {produto['descricao']}.")
                bruto_cent = int(round(preco_cent * qtd))
                subtotal_cent += bruto_cent
                itens_calculados.append((produto, qtd, preco_cent, bruto_cent))

            desconto_cent = int(round(subtotal_cent * desconto_pct / 100))
            total_cent = subtotal_cent - desconto_cent
            if total_cent <= 0:
                raise PdvError("O total da venda deve ser maior que zero.")

            pagamentos_cent = 0
            pagamentos_ok = []
            for pg in pagamentos:
                if not isinstance(pg, dict):
                    raise PdvError("Pagamento inválido.")
                forma = str(pg.get("forma_pagamento") or "").strip().upper()
                if forma not in self.FORMAS_PAGAMENTO:
                    raise PdvError("Somente pagamento em dinheiro está habilitado neste módulo.")
                valor_cent = int(round(self._numero(pg.get("valor"), "Valor do pagamento") * 100))
                if valor_cent <= 0:
                    raise PdvError("O valor do pagamento deve ser maior que zero.")
                pagamentos_cent += valor_cent
                pagamentos_ok.append((forma, valor_cent))
            # O PDV envia o valor líquido destinado à venda e informa o troco separadamente.
            # Assim, a soma dos pagamentos registrados deve ser exatamente o total da venda.
            if pagamentos_cent != total_cent:
                raise PdvError("A soma dos pagamentos deve corresponder exatamente ao total da venda.")

            cursor = conn.execute(
                """INSERT INTO vendas (uuid_local,terminal_id,operador_id,vendedor_id,subtotal,desconto_percentual,
                   desconto_valor,total_liquido,troco,status,criado_em,finalizado_em)
                   VALUES (?,?,?,?,?,?,?,?,?,'FINALIZADA',?,?)""",
                (uuid_local, terminal, int(usuario_id), int(vendedor["id"]) if vendedor else None,
                 subtotal_cent/100, desconto_pct, desconto_cent/100, total_cent/100, troco, agora, agora),
            )
            venda_id = int(cursor.lastrowid)
            bruto_acumulado = 0
            desconto_acumulado = 0
            for produto, qtd, preco_cent, bruto_cent in itens_calculados:
                bruto_acumulado += bruto_cent
                desconto_novo_acumulado = int(round(bruto_acumulado * desconto_pct / 100))
                desconto_item_cent = desconto_novo_acumulado - desconto_acumulado
                desconto_acumulado = desconto_novo_acumulado
                item_total_cent = bruto_cent - desconto_item_cent
                conn.execute(
                    "INSERT INTO venda_itens (venda_id,produto_id,quantidade,preco_unitario,desconto_item,total_item) VALUES (?,?,?,?,?,?)",
                    (venda_id, int(produto["id"]), qtd, preco_cent/100,
                     desconto_item_cent/100, item_total_cent/100),
                )
                saldo = round(float(produto["estoque_atual"])-qtd, 4)
                conn.execute("UPDATE produtos SET estoque_atual=?, atualizado_em=? WHERE id=?", (saldo, agora, int(produto["id"])))
                conn.execute(
                    """INSERT INTO estoque_kardex (produto_id,tipo_movimento,quantidade,custo_unitario,saldo_apos,
                       referencia_tipo,referencia_id,observacao,criado_em) VALUES (?,'VENDA',?,?,?,?,?,?,?)""",
                    (int(produto["id"]), -qtd, 0, saldo, "VENDA", venda_id, f"Baixa pela venda #{venda_id}", agora),
                )
            for forma, valor_cent in pagamentos_ok:
                conn.execute(
                    "INSERT INTO venda_pagamentos (venda_id,forma_pagamento,valor,parcelas,status_transacao) VALUES (?,?,?,1,'APROVADA')",
                    (venda_id, forma, valor_cent/100),
                )
            return {"venda_id": venda_id, "total": total_cent/100, "subtotal": subtotal_cent/100,
                    "desconto": desconto_cent/100, "troco": troco, "duplicada": False}

    @staticmethod
    def _numero(valor, campo):
        try:
            n = float(valor)
        except (TypeError, ValueError):
            raise PdvError(f"{campo} deve ser numérico.")
        if not math.isfinite(n):
            raise PdvError(f"{campo} inválido.")
        return n

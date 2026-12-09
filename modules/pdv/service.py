"""Finalização transacional de vendas do PDV."""
from datetime import date, datetime
from contextlib import contextmanager
import math
import re
import sqlite3
from database.db_manager import DatabaseManager
from modules.caixa.service import CaixaError, CaixaService


class PdvError(Exception):
    pass


class PdvConflict(PdvError):
    """A chave idempotente já identifica uma venda com conteúdo diferente."""

    def __init__(self, mensagem: str, venda_id: int | None = None):
        super().__init__(mensagem)
        self.venda_id = venda_id


class PdvService:
    FORMAS_PAGAMENTO = {"DINHEIRO"}

    def __init__(self, db: DatabaseManager):
        self.db = db
        self.caixa_svc = CaixaService(db)

    @contextmanager
    def _transacao(self, conn=None):
        if conn is not None:
            yield conn
        else:
            with self.db.atomic_tx() as transacao:
                yield transacao

    def finalizar_venda(self, usuario_id: int, dados: dict, conn=None) -> dict:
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
        troco_cent = int(round(troco * 100))

        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._transacao(conn) as conn:
            sessao_caixa_id = dados.get("sessao_caixa_id")
            existente = conn.execute("SELECT id,total_liquido,troco,valor_recebido FROM vendas WHERE uuid_local=?", (uuid_local,)).fetchone()
            if existente:
                if not self._mesmos_dados_comerciais(conn, int(existente["id"]), dados):
                    raise PdvConflict(
                        "Este identificador já foi usado por outra venda; confira a venda existente.",
                        venda_id=int(existente["id"]),
                    )
                return {"venda_id": int(existente["id"]), "total": round(float(existente["total_liquido"]), 2),
                        "troco": round(float(existente["troco"]), 2),
                        "valor_recebido_dinheiro": round(float(existente["valor_recebido"]), 2), "duplicada": True}

            if sessao_caixa_id is None:
                raise PdvError("Informe uma sessão de caixa antes de finalizar uma venda.")
            try:
                sessao_caixa_id = self.caixa_svc.validar_sessao_venda(
                    conn, int(sessao_caixa_id), terminal, int(usuario_id)
                )
            except (CaixaError, TypeError, ValueError) as exc:
                raise PdvError(str(exc) or "Sessão de caixa inválida.") from exc

            vendedor = conn.execute(
                "SELECT id, desconto_max_percentual FROM vendedores WHERE usuario_id=? AND ativo=1 ORDER BY id LIMIT 1",
                (int(usuario_id),),
            ).fetchone()
            limite = float(vendedor["desconto_max_percentual"]) if vendedor else 0.0
            if desconto_pct > limite + 1e-9:
                raise PdvError(f"Desconto de {desconto_pct:g}% excede o limite individual do vendedor ({limite:g}%).")

            itens_calculados = []
            quantidades_por_produto = {}
            produtos_por_id = {}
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
                    "SELECT id, descricao, unidade, preco_venda, estoque_atual, permite_fracionado, controla_lote_validade FROM produtos WHERE id=? AND ativo=1",
                    (produto_id,),
                ).fetchone()
                if not produto:
                    raise PdvError(f"Produto #{produto_id} não encontrado ou inativo.")
                if not bool(produto["permite_fracionado"]) and abs(qtd - round(qtd)) > 1e-9:
                    raise PdvError(f"O produto {produto['descricao']} não permite quantidade fracionada.")
                estoque = float(produto["estoque_atual"])
                produto_id_real = int(produto["id"])
                quantidade_acumulada = quantidades_por_produto.get(produto_id_real, 0.0) + qtd
                if quantidade_acumulada > estoque + 1e-9:
                    raise PdvError(f"Estoque insuficiente para {produto['descricao']}. Disponível: {estoque:g}.")
                if bool(produto["controla_lote_validade"]):
                    disponivel_lotes = float(conn.execute(
                        """SELECT COALESCE(SUM(quantidade_disponivel),0) FROM estoque_lotes
                           WHERE produto_id=? AND quantidade_disponivel>0
                             AND (data_validade IS NULL OR date(data_validade)>=date('now','localtime'))""",
                        (produto_id_real,),
                    ).fetchone()[0])
                    if quantidade_acumulada > disponivel_lotes + 1e-9:
                        raise PdvError(f"Lote/validade insuficiente para {produto['descricao']}; verifique lotes vencidos ou não cadastrados.")
                quantidades_por_produto[produto_id_real] = quantidade_acumulada
                produtos_por_id[produto_id_real] = produto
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
            valor_recebido_in = dados.get("valor_recebido_dinheiro", (total_cent + troco_cent) / 100)
            valor_recebido_cent = int(round(self._numero(valor_recebido_in, "Valor recebido em dinheiro") * 100))
            if valor_recebido_cent != total_cent + troco_cent:
                raise PdvError("O valor recebido deve ser igual ao total da venda mais o troco.")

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
                """INSERT INTO vendas (uuid_local,sessao_caixa_id,terminal_id,operador_id,vendedor_id,subtotal,desconto_percentual,
                   desconto_valor,total_liquido,troco,valor_recebido,status,criado_em,finalizado_em)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,'FINALIZADA',?,?)""",
                (uuid_local, sessao_caixa_id, terminal, int(usuario_id), int(vendedor["id"]) if vendedor else None,
                 subtotal_cent/100, desconto_pct, desconto_cent/100, total_cent/100, troco_cent/100,
                 valor_recebido_cent/100, agora, agora),
            )
            venda_id = int(cursor.lastrowid)
            bruto_acumulado = 0
            desconto_acumulado = 0
            linhas_venda_por_produto = {}
            for produto, qtd, preco_cent, bruto_cent in itens_calculados:
                bruto_acumulado += bruto_cent
                desconto_novo_acumulado = int(round(bruto_acumulado * desconto_pct / 100))
                desconto_item_cent = desconto_novo_acumulado - desconto_acumulado
                desconto_acumulado = desconto_novo_acumulado
                item_total_cent = bruto_cent - desconto_item_cent
                item_cursor = conn.execute(
                    "INSERT INTO venda_itens (venda_id,produto_id,quantidade,preco_unitario,desconto_item,total_item) VALUES (?,?,?,?,?,?)",
                    (venda_id, int(produto["id"]), qtd, preco_cent/100,
                     desconto_item_cent/100, item_total_cent/100),
                )
                linhas_venda_por_produto.setdefault(int(produto["id"]), []).append((int(item_cursor.lastrowid), qtd))

            # A baixa é consolidada por produto e condicionada ao saldo atual. BEGIN IMMEDIATE
            # serializa escritores; a condição também protege contra mudanças inesperadas.
            for produto_id, quantidade in quantidades_por_produto.items():
                produto = produtos_por_id[produto_id]
                if bool(produto["controla_lote_validade"]):
                    for venda_item_id, qtd_linha in linhas_venda_por_produto[produto_id]:
                        restante = float(qtd_linha)
                        lotes = conn.execute(
                            """SELECT id,lote_codigo,custo_unitario,quantidade_disponivel FROM estoque_lotes
                               WHERE produto_id=? AND quantidade_disponivel>0
                                 AND (data_validade IS NULL OR date(data_validade)>=date('now','localtime'))
                               ORDER BY CASE WHEN data_validade IS NULL THEN 1 ELSE 0 END,
                                        date(data_validade),id""",
                            (produto_id,),
                        ).fetchall()
                        for lote in lotes:
                            if restante <= 1e-9:
                                break
                            tomar = min(restante, float(lote["quantidade_disponivel"]))
                            atualizado_lote = conn.execute(
                                """UPDATE estoque_lotes SET quantidade_disponivel=ROUND(quantidade_disponivel-?,4)
                                   WHERE id=? AND quantidade_disponivel+0.000000001>=?""",
                                (tomar, int(lote["id"]), tomar),
                            )
                            if atualizado_lote.rowcount != 1:
                                raise PdvError("O lote foi alterado durante a venda; tente novamente.")
                            conn.execute("INSERT INTO venda_lotes(venda_item_id,lote_id,quantidade) VALUES (?,?,?)",
                                         (venda_item_id, int(lote["id"]), tomar))
                            atualizado_produto = conn.execute(
                                """UPDATE produtos SET estoque_atual=ROUND(estoque_atual-?,4), atualizado_em=?
                                   WHERE id=? AND ativo=1 AND estoque_atual+0.000000001>=?""",
                                (tomar, agora, produto_id, tomar),
                            )
                            if atualizado_produto.rowcount != 1:
                                raise PdvError(f"Estoque insuficiente para {produto['descricao']}; a venda não foi registrada.")
                            saldo_lote = float(conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (produto_id,)).fetchone()[0])
                            conn.execute(
                                """INSERT INTO estoque_kardex
                                   (produto_id,tipo_movimento,quantidade,custo_unitario,saldo_apos,referencia_tipo,
                                    referencia_id,observacao,criado_em,lote_id)
                                   VALUES (?,'VENDA',?,?,?,?,?,?,?,?)""",
                                (produto_id, -tomar, float(lote["custo_unitario"]), saldo_lote, "VENDA", venda_id,
                                 f"Baixa FEFO pela venda #{venda_id}; lote {lote['lote_codigo']}", agora, int(lote["id"])),
                            )
                            restante = round(restante - tomar, 4)
                        if restante > 1e-9:
                            raise PdvError(f"Lotes elegíveis insuficientes para {produto['descricao']}; a venda não foi registrada.")
                    continue
                atualizado = conn.execute(
                    """UPDATE produtos SET estoque_atual=ROUND(estoque_atual-?,4), atualizado_em=?
                       WHERE id=? AND ativo=1 AND estoque_atual + 0.000000001 >= ?""",
                    (quantidade, agora, produto_id, quantidade),
                )
                if atualizado.rowcount != 1:
                    raise PdvError(f"Estoque insuficiente para {produto['descricao']}; a venda não foi registrada.")
                saldo = float(conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (produto_id,)).fetchone()[0])
                if saldo < -1e-9:
                    raise PdvError(f"Estoque insuficiente para {produto['descricao']}; a venda não foi registrada.")
                if saldo < 0:
                    saldo = 0.0
                    conn.execute("UPDATE produtos SET estoque_atual=0 WHERE id=?", (produto_id,))
                conn.execute(
                    """INSERT INTO estoque_kardex (produto_id,tipo_movimento,quantidade,custo_unitario,saldo_apos,
                       referencia_tipo,referencia_id,observacao,criado_em) VALUES (?,'VENDA',?,?,?,?,?,?,?)""",
                    (produto_id, -quantidade, 0, saldo, "VENDA", venda_id, f"Baixa pela venda #{venda_id}", agora),
                )
            for forma, valor_cent in pagamentos_ok:
                conn.execute(
                    "INSERT INTO venda_pagamentos (venda_id,forma_pagamento,valor,parcelas,status_transacao) VALUES (?,?,?,1,'RECEBIDO_DINHEIRO')",
                    (venda_id, forma, valor_cent/100),
                )
            return {"venda_id": venda_id, "total": total_cent/100, "subtotal": subtotal_cent/100,
                    "desconto": desconto_cent/100, "troco": troco_cent/100,
                    "valor_recebido_dinheiro": valor_recebido_cent/100, "duplicada": False}

    @staticmethod
    def _numero(valor, campo):
        try:
            n = float(valor)
        except (TypeError, ValueError):
            raise PdvError(f"{campo} deve ser numérico.")
        if not math.isfinite(n):
            raise PdvError(f"{campo} inválido.")
        return n

    def _mesmos_dados_comerciais(self, conn, venda_id: int, dados: dict) -> bool:
        """Compara os campos comerciais persistidos, ignorando metadados/preços do cliente."""
        try:
            terminal = str(dados.get("terminal_id") or "CAIXA-01").strip()
            desconto = self._numero(dados.get("desconto_percentual", 0), "Desconto")
            troco_cent = int(round(self._numero(dados.get("troco", 0), "Troco") * 100))
            itens_in = dados.get("itens")
            pagamentos_in = dados.get("pagamentos")
            if not isinstance(itens_in, list) or not isinstance(pagamentos_in, list):
                return False
            itens_entrada = {}
            for item in itens_in:
                if not isinstance(item, dict):
                    return False
                produto_id = int(item.get("produto_id"))
                quantidade = self._numero(item.get("quantidade"), "Quantidade")
                if quantidade <= 0:
                    return False
                itens_entrada[produto_id] = itens_entrada.get(produto_id, 0.0) + quantidade
            pagamentos_entrada = []
            for pagamento in pagamentos_in:
                if not isinstance(pagamento, dict):
                    return False
                forma = str(pagamento.get("forma_pagamento") or "").strip().upper()
                valor = int(round(self._numero(pagamento.get("valor"), "Valor do pagamento") * 100))
                pagamentos_entrada.append((forma, valor))
        except (PdvError, TypeError, ValueError, OverflowError):
            return False

        venda = conn.execute(
            "SELECT terminal_id,desconto_percentual,troco,total_liquido,valor_recebido,sessao_caixa_id FROM vendas WHERE id=?", (venda_id,)
        ).fetchone()
        itens_db = {}
        for row in conn.execute(
            "SELECT produto_id,quantidade FROM venda_itens WHERE venda_id=?", (venda_id,)
        ):
            produto_id = int(row["produto_id"])
            itens_db[produto_id] = itens_db.get(produto_id, 0.0) + float(row["quantidade"])
        pagamentos_db = []
        for row in conn.execute(
            "SELECT forma_pagamento,valor FROM venda_pagamentos WHERE venda_id=?", (venda_id,)
        ):
            forma = str(row["forma_pagamento"]).upper()
            pagamentos_db.append((forma, int(round(float(row["valor"]) * 100))))

        return (
            venda is not None
            and venda["terminal_id"] == terminal
            and (dados.get("sessao_caixa_id") is None or venda["sessao_caixa_id"] == int(dados["sessao_caixa_id"]))
            and math.isclose(float(venda["desconto_percentual"]), desconto, abs_tol=1e-9)
            and int(round(float(venda["troco"]) * 100)) == troco_cent
            and int(round(self._numero(dados.get("valor_recebido_dinheiro", float(venda["valor_recebido"])), "Valor recebido em dinheiro") * 100))
                == int(round(float(venda["valor_recebido"]) * 100))
            and set(itens_entrada) == set(itens_db)
            and all(math.isclose(itens_entrada[k], itens_db[k], abs_tol=1e-6) for k in itens_entrada)
            and sorted(pagamentos_entrada) == sorted(pagamentos_db)
        )

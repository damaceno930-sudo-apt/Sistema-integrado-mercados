"""Cancelamento integral, auditável e atômico de vendas do PDV."""
from __future__ import annotations

import math
from datetime import datetime

from core.auditoria_correcoes import AuditoriaErro, ServicoAuditoriaCorrecoes


class VendaCancelamentoError(Exception):
    """Erro de validação ou integridade durante o cancelamento da venda."""


class VendaCancelamentoService:
    MAX_MOTIVO = 500

    def __init__(self, db):
        self.db = db
        self.auditoria = ServicoAuditoriaCorrecoes(db)

    def cancelar(self, venda_id, usuario_id, pin_gerente, motivo, sessao_caixa_id):
        texto = str(motivo or "").strip()
        if not texto:
            raise VendaCancelamentoError("Informe o motivo do cancelamento.")
        if len(texto) > self.MAX_MOTIVO:
            raise VendaCancelamentoError("O motivo deve ter até 500 caracteres.")
        try:
            venda_id = int(venda_id)
            usuario_id = int(usuario_id)
            sessao_caixa_id = int(sessao_caixa_id)
        except (TypeError, ValueError, OverflowError) as exc:
            raise VendaCancelamentoError("Venda, operador e sessão de caixa são obrigatórios e devem ser válidos.") from exc
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        with self.db.atomic_tx() as conn:
            ja = conn.execute("SELECT * FROM venda_cancelamentos WHERE venda_id=?", (venda_id,)).fetchone()
            if ja:
                if ja["motivo"] != texto:
                    raise VendaCancelamentoError("A venda já foi cancelada com motivo diferente; não é possível reprocessá-la.")
                return {**dict(ja), "duplicado": True}

            venda = conn.execute("SELECT id,status,total_liquido FROM vendas WHERE id=?", (venda_id,)).fetchone()
            if not venda:
                raise VendaCancelamentoError(f"Venda #{venda_id} não encontrada.")
            if venda["status"] != "FINALIZADA":
                raise VendaCancelamentoError("Somente venda FINALIZADA pode ser cancelada.")
            devolvida = conn.execute(
                """SELECT COUNT(*) FROM devolucao_itens di JOIN devolucoes d ON d.id=di.devolucao_id
                   WHERE d.venda_origem_id=?""", (venda_id,)
            ).fetchone()[0]
            if int(devolvida or 0):
                raise VendaCancelamentoError(
                    "A venda já tem devolução parcial; conclua o ressarcimento pelo fluxo de devolução em vez do cancelamento integral."
                )

            sessao = conn.execute(
                "SELECT id FROM caixas_sessoes WHERE id=? AND operador_id=? AND status='ABERTA'",
                (sessao_caixa_id, usuario_id),
            ).fetchone()
            if not sessao:
                raise VendaCancelamentoError("É necessária uma sessão de caixa ABERTA do operador atual.")

            pagamentos = conn.execute(
                "SELECT id,forma_pagamento,valor,status_transacao FROM venda_pagamentos WHERE venda_id=? ORDER BY id",
                (venda_id,),
            ).fetchall()
            if not pagamentos:
                raise VendaCancelamentoError("A venda não possui pagamentos para conferir.")
            total_cent = 0
            for pg in pagamentos:
                if str(pg["forma_pagamento"]).strip().upper() != "DINHEIRO":
                    raise VendaCancelamentoError("Cancelamento indisponível: somente pagamentos em dinheiro são suportados.")
                if str(pg["status_transacao"]).upper() != "RECEBIDO_DINHEIRO":
                    raise VendaCancelamentoError("Todos os pagamentos precisam estar RECEBIDO_DINHEIRO e não cancelados.")
                try:
                    valor = float(pg["valor"])
                except (TypeError, ValueError, OverflowError) as exc:
                    raise VendaCancelamentoError("Valor de pagamento inválido.") from exc
                if not math.isfinite(valor) or valor <= 0:
                    raise VendaCancelamentoError("Valor de pagamento inválido.")
                total_cent += int(round(valor * 100))
            venda_cent = int(round(float(venda["total_liquido"]) * 100))
            if total_cent != venda_cent:
                raise VendaCancelamentoError("A soma dos pagamentos recebidos não corresponde ao total líquido da venda.")

            try:
                autorizador_id = self.auditoria.validar_pin_gerente(
                    conn, pin_gerente=pin_gerente, acao="CANCELAMENTO_VENDA",
                    entidade="vendas", registro_id=str(venda_id),
                    detalhes=f"Motivo: {texto} | Total líquido: {total_cent / 100:.2f}",
                    usuario_operador_id=usuario_id,
                )
            except AuditoriaErro as exc:
                raise VendaCancelamentoError(str(exc)) from exc

            itens = conn.execute(
                """SELECT vi.id,vi.produto_id,vi.quantidade,p.controla_lote_validade,p.preco_custo
                   FROM venda_itens vi JOIN produtos p ON p.id=vi.produto_id
                   WHERE vi.venda_id=? AND vi.cancelado=0 ORDER BY vi.id""", (venda_id,),
            ).fetchall()
            if not itens:
                raise VendaCancelamentoError("A venda não possui itens originais não cancelados para reverter.")

            por_produto = {}
            lotes_produto = {}
            for item in itens:
                qtd = float(item["quantidade"])
                if not math.isfinite(qtd) or qtd <= 0:
                    raise VendaCancelamentoError("Quantidade inválida em item original da venda.")
                produto_id = int(item["produto_id"])
                por_produto[produto_id] = por_produto.get(produto_id, 0.0) + qtd
                if bool(item["controla_lote_validade"]):
                    aloc = conn.execute(
                        """SELECT vl.lote_id,vl.quantidade,l.produto_id,l.custo_unitario
                           FROM venda_lotes vl JOIN estoque_lotes l ON l.id=vl.lote_id
                           WHERE vl.venda_item_id=? ORDER BY vl.lote_id""", (int(item["id"]),),
                    ).fetchall()
                    if not aloc or abs(sum(float(a["quantidade"]) for a in aloc) - qtd) > 0.0001:
                        raise VendaCancelamentoError(f"Alocação de lote ausente ou inconsistente no item #{int(item['id'])}.")
                    for a in aloc:
                        if int(a["produto_id"]) != produto_id or not math.isfinite(float(a["quantidade"])) or float(a["quantidade"]) <= 0:
                            raise VendaCancelamentoError(f"Alocação de lote inconsistente no item #{int(item['id'])}.")
                        chave = (produto_id, int(a["lote_id"]))
                        if chave not in lotes_produto:
                            lotes_produto[chave] = [0.0, float(a["custo_unitario"])]
                        lotes_produto[chave][0] += float(a["quantidade"])

            # Todas as validações ocorrem antes da primeira mutação; BEGIN IMMEDIATE mantém
            # estoque, lotes, caixa, pagamentos, auditoria e registro indivisíveis.
            atualizado = conn.execute("UPDATE vendas SET status='CANCELADA' WHERE id=? AND status='FINALIZADA'", (venda_id,))
            if atualizado.rowcount != 1:
                raise VendaCancelamentoError("A venda foi alterada durante o cancelamento.")
            conn.execute("UPDATE venda_pagamentos SET status_transacao='CANCELADA' WHERE venda_id=?", (venda_id,))
            conn.execute("UPDATE venda_itens SET cancelado=1 WHERE venda_id=? AND cancelado=0", (venda_id,))

            for produto_id, qtd in por_produto.items():
                cur = conn.execute(
                    "UPDATE produtos SET estoque_atual=ROUND(estoque_atual+?,4),atualizado_em=? WHERE id=?",
                    (qtd, agora, produto_id),
                )
                if cur.rowcount != 1:
                    raise VendaCancelamentoError(f"Produto #{produto_id} não encontrado ao repor estoque.")
                saldo = float(conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (produto_id,)).fetchone()[0])
                if saldo < 0:
                    raise VendaCancelamentoError("Saldo de estoque inválido após reposição.")
                lotes = [(lote_id, vals) for (pid, lote_id), vals in lotes_produto.items() if pid == produto_id]
                if lotes:
                    for lote_id, (qtd_lote, custo) in lotes:
                        conn.execute("UPDATE estoque_lotes SET quantidade_disponivel=ROUND(quantidade_disponivel+?,4) WHERE id=?", (qtd_lote, lote_id))
                        conn.execute(
                            """INSERT INTO estoque_kardex(produto_id,tipo_movimento,quantidade,custo_unitario,saldo_apos,
                               referencia_tipo,referencia_id,observacao,criado_em,lote_id)
                               VALUES (?,'CANCELAMENTO_VENDA',?,?,?,?,?,?,?,?)""",
                            (produto_id, qtd_lote, custo, saldo, "CANCELAMENTO_VENDA", venda_id,
                             f"Cancelamento da venda #{venda_id}; operador #{usuario_id}; justificativa: {texto}", agora, lote_id),
                        )
                else:
                    custo = float(conn.execute("SELECT preco_custo FROM produtos WHERE id=?", (produto_id,)).fetchone()[0])
                    conn.execute(
                        """INSERT INTO estoque_kardex(produto_id,tipo_movimento,quantidade,custo_unitario,saldo_apos,
                           referencia_tipo,referencia_id,observacao,criado_em)
                           VALUES (?,'CANCELAMENTO_VENDA',?,?,?,?,?,?,?)""",
                        (produto_id, qtd, custo, saldo, "CANCELAMENTO_VENDA", venda_id,
                         f"Cancelamento da venda #{venda_id}; operador #{usuario_id}; justificativa: {texto}", agora),
                    )

            conn.execute(
                """INSERT INTO caixas_movimentos(sessao_id,usuario_id,tipo,valor,motivo,criado_em)
                   VALUES (?,?,'SANGRIA',?,?,?)""",
                (sessao_caixa_id, usuario_id, total_cent / 100,
                 f"Cancelamento venda #{venda_id}: {texto}", agora),
            )
            cur = conn.execute(
                """INSERT INTO venda_cancelamentos
                   (venda_id,ator_usuario_id,autorizador_usuario_id,motivo,valor,sessao_caixa_id,criado_em)
                   VALUES (?,?,?,?,?,?,?)""",
                (venda_id, usuario_id, autorizador_id, texto, total_cent / 100, sessao_caixa_id, agora),
            )
            return {"id": int(cur.lastrowid), "venda_id": venda_id, "ator_usuario_id": usuario_id,
                    "autorizador_usuario_id": autorizador_id, "motivo": texto, "valor": total_cent / 100,
                    "sessao_caixa_id": sessao_caixa_id, "criado_em": agora, "duplicado": False}

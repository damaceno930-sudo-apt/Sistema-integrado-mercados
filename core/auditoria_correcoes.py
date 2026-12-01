import math
from datetime import datetime
from typing import Any
from database.db_manager import DatabaseManager


class AuditoriaErro(Exception):
    """Erro de validação, idempotência, estorno ou conciliação financeira/estoque."""


class ServicoAuditoriaCorrecoes:
    """
    Camada de saneamento e integridade entre Estoque, Financeiro, Crediário,
    Pagamentos/Estornos e Idempotência de Vendas.
    """

    def __init__(self, db: DatabaseManager):
        self.db = db

    def validar_pin_gerente(
        self,
        conn,
        pin_gerente: str | None,
        acao: str,
        entidade: str,
        registro_id: str,
        detalhes: str = "",
        usuario_operador_id: int | None = None,
    ) -> int:
        if not pin_gerente:
            raise AuditoriaErro("PIN do gerente é obrigatório para esta operação.")

        gerentes = conn.execute(
            """
            SELECT id, pin_gerente_hash, pin_gerente_salt
            FROM usuarios
            WHERE ativo = 1
              AND UPPER(perfil) IN ('GERENTE', 'ADMIN')
              AND pin_gerente_hash IS NOT NULL
              AND pin_gerente_salt IS NOT NULL
            """
        ).fetchall()

        for g in gerentes:
            if self.db.verify_secret(str(pin_gerente), g["pin_gerente_hash"], g["pin_gerente_salt"]):
                autorizador_id = int(g["id"])
                ator_id = int(usuario_operador_id) if usuario_operador_id else autorizador_id
                conn.execute(
                    """
                    INSERT INTO logs_auditoria
                        (usuario_id, autorizador_id, acao, entidade, registro_id, detalhes)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (ator_id, autorizador_id, acao, entidade, str(registro_id), detalhes.strip()),
                )
                return autorizador_id

        raise AuditoriaErro("PIN de gerente inválido ou sem permissão.")

    def buscar_venda_por_uuid(self, uuid_local: str | None) -> dict[str, Any] | None:
        if not uuid_local:
            return None
        chave = uuid_local.strip()
        if not chave:
            return None

        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT id, status, total_liquido, troco, uuid_local FROM vendas WHERE uuid_local = ?",
                (chave,),
            ).fetchone()
        return dict(row) if row else None

    def estornar_pagamento(
        self,
        venda_pagamento_id: int,
        pin_gerente: str | None = None,
        motivo: str = "Estorno de pagamento",
        provedor_tef: Any | None = None,
        sessao_caixa_id: int | None = None,
        usuario_id: int | None = None,
    ) -> dict[str, Any]:
        motivo_limpo = (motivo or "").strip()
        if not motivo_limpo:
            raise AuditoriaErro("Informe o motivo do estorno.")

        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        with self.db.atomic_tx() as conn:
            pag = conn.execute(
                """
                SELECT vp.*, v.cliente_id, v.status AS venda_status
                FROM venda_pagamentos vp
                JOIN vendas v ON v.id = vp.venda_id
                WHERE vp.id = ?
                """,
                (int(venda_pagamento_id),),
            ).fetchone()

            if not pag:
                raise AuditoriaErro(f"Pagamento #{venda_pagamento_id} não encontrado.")
            if pag["status_transacao"] == "CANCELADA":
                raise AuditoriaErro(f"Pagamento #{venda_pagamento_id} já está estornado/cancelado.")

            autorizador_id = self.validar_pin_gerente(
                conn,
                pin_gerente=pin_gerente,
                acao="ESTORNO_PAGAMENTO",
                entidade="venda_pagamentos",
                registro_id=str(venda_pagamento_id),
                detalhes=f"Venda #{pag['venda_id']} | Forma: {pag['forma_pagamento']} | Valor: R$ {float(pag['valor']):.2f} | Motivo: {motivo_limpo}",
                usuario_operador_id=usuario_id,
            )

            forma = str(pag["forma_pagamento"]).upper()
            valor = round(float(pag["valor"]), 2)

            if forma in ("CREDITO", "DEBITO", "PIX", "VOUCHER") and provedor_tef is not None:
                if pag["nsu_autorizacao"]:
                    resp = provedor_tef.cancelar(pag["nsu_autorizacao"], valor)
                    if isinstance(resp, dict) and resp.get("aprovada") is False:
                        raise AuditoriaErro(resp.get("mensagem") or "Falha ao estornar transação no TEF.")

            conn.execute(
                "UPDATE venda_pagamentos SET status_transacao = 'CANCELADA' WHERE id = ?",
                (int(venda_pagamento_id),),
            )

            if forma == "CREDIARIO" and pag["cliente_id"]:
                conn.execute(
                    """
                    UPDATE clientes
                    SET saldo_devedor = MAX(0.0, ROUND(saldo_devedor - ?, 2))
                    WHERE id = ?
                    """,
                    (valor, int(pag["cliente_id"])),
                )

            if forma == "DINHEIRO" and sessao_caixa_id:
                sessao = conn.execute(
                    "SELECT id, status FROM caixas_sessoes WHERE id = ?",
                    (int(sessao_caixa_id),),
                ).fetchone()
                if sessao and sessao["status"] == "ABERTA":
                    conn.execute(
                        """
                        INSERT INTO caixas_movimentos
                            (sessao_id, usuario_id, tipo, valor, motivo, criado_em)
                        VALUES (?, ?, 'SANGRIA', ?, ?, ?)
                        """,
                        (
                            int(sessao_caixa_id),
                            # Correção auditoria: antes usava o usuário fixo 1 (podia não existir -> erro de FK).
                            int(usuario_id) if usuario_id else autorizador_id,
                            valor,
                            f"Estorno venda #{pag['venda_id']}: {motivo_limpo}",
                            agora,
                        ),
                    )

        return {
            "venda_pagamento_id": int(venda_pagamento_id),
            "venda_id": int(pag["venda_id"]),
            "forma_pagamento": forma,
            "valor_estornado": valor,
            "status_transacao": "CANCELADA",
            "estornado_em": agora,
        }

    def processar_devolucao_completa(
        self,
        usuario_id: int,
        itens: list[dict[str, Any]],
        forma_ressarcimento: str,
        motivo: str,
        pin_gerente: str | None = None,
        venda_origem_id: int | None = None,
        cliente_id: int | None = None,
        sessao_caixa_id: int | None = None,
    ) -> dict[str, Any]:
        if not itens:
            raise AuditoriaErro("Informe ao menos um item para devolução.")
        motivo_limpo = (motivo or "").strip()
        if not motivo_limpo:
            raise AuditoriaErro("Informe o motivo da devolução.")

        forma_norm = (forma_ressarcimento or "").strip().upper()
        formas_validas = {"ABATER_CREDIARIO", "CREDITO_LOJA", "DINHEIRO", "TROCA_DIRETA"}
        if forma_norm not in formas_validas:
            raise AuditoriaErro(f"Forma de ressarcimento inválida. Use: {sorted(formas_validas)}.")

        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        total_devolvido_cents = 0
        itens_processados: list[dict[str, Any]] = []

        with self.db.atomic_tx() as conn:
            self.validar_pin_gerente(
                conn,
                pin_gerente=pin_gerente,
                acao="DEVOLUCAO_MERCADORIA",
                entidade="vendas" if venda_origem_id else "estoque_kardex",
                registro_id=str(venda_origem_id or "AVULSA"),
                detalhes=f"Forma: {forma_norm} | Motivo: {motivo_limpo}",
                usuario_operador_id=usuario_id,
            )

            for item in itens:
                try:
                    produto_id = int(item["produto_id"])
                    qtd_bruta = float(item.get("quantidade", 0.0))
                    preco_bruto = item.get("preco_unitario")
                    preco_informado = None if preco_bruto is None else float(preco_bruto)
                except (KeyError, TypeError, ValueError, AttributeError) as exc:
                    raise AuditoriaErro("Item de devolução inválido: informe produto_id, quantidade e preço numéricos.") from exc
                # Correção auditoria: NaN/Infinity passavam em "qtd <= 0" e quebravam depois com ValueError (500).
                if not math.isfinite(qtd_bruta) or (preco_informado is not None and not math.isfinite(preco_informado)):
                    raise AuditoriaErro(f"Quantidade ou preço inválido para o produto #{produto_id}.")
                qtd = round(qtd_bruta, 4)
                if qtd <= 0:
                    raise AuditoriaErro(f"Quantidade inválida para devolução do produto #{produto_id}.")

                prod = conn.execute(
                    "SELECT id, descricao, preco_custo, preco_venda, estoque_atual FROM produtos WHERE id = ?",
                    (produto_id,),
                ).fetchone()
                if not prod:
                    raise AuditoriaErro(f"Produto #{produto_id} não encontrado.")

                preco_unit = round(preco_informado if preco_informado is not None else float(prod["preco_venda"]), 2)
                if preco_unit < 0:
                    raise AuditoriaErro("Preço unitário da devolução não pode ser negativo.")

                valor_item_cents = round(qtd * preco_unit * 100)
                total_devolvido_cents += valor_item_cents

                novo_saldo_estoque = round(float(prod["estoque_atual"]) + qtd, 4)
                custo_unit = round(float(prod["preco_custo"]), 4)

                conn.execute(
                    "UPDATE produtos SET estoque_atual = ?, atualizado_em = ? WHERE id = ?",
                    (novo_saldo_estoque, agora, produto_id),
                )

                conn.execute(
                    """
                    INSERT INTO estoque_kardex
                        (produto_id, tipo_movimento, quantidade, custo_unitario, saldo_apos,
                         referencia_tipo, referencia_id, observacao, criado_em)
                    VALUES (?, 'ENTRADA_DEVOLUCAO', ?, ?, ?, 'DEVOLUCAO', ?, ?, ?)
                    """,
                    (
                        produto_id,
                        qtd,
                        custo_unit,
                        novo_saldo_estoque,
                        venda_origem_id,
                        f"{motivo_limpo} ({forma_norm})",
                        agora,
                    ),
                )

                itens_processados.append(
                    {
                        "produto_id": produto_id,
                        "descricao": prod["descricao"],
                        "quantidade": qtd,
                        "preco_unitario": preco_unit,
                        "valor_item": round(valor_item_cents / 100, 2),
                        "estoque_apos": novo_saldo_estoque,
                    }
                )

            valor_total_devolvido = round(total_devolvido_cents / 100, 2)
            abatido_crediario = 0.0

            if forma_norm == "ABATER_CREDIARIO":
                if not cliente_id:
                    raise AuditoriaErro("Informe o cliente para abater o valor no crediário.")

                cli = conn.execute(
                    "SELECT id, saldo_devedor FROM clientes WHERE id = ?",
                    (int(cliente_id),),
                ).fetchone()
                if not cli:
                    raise AuditoriaErro(f"Cliente #{cliente_id} não encontrado.")

                restante_abater_cents = min(
                    total_devolvido_cents,
                    round(float(cli["saldo_devedor"]) * 100),
                )
                abatido_crediario = round(restante_abater_cents / 100, 2)

                conn.execute(
                    """
                    UPDATE clientes
                    SET saldo_devedor = MAX(0.0, ROUND(saldo_devedor - ?, 2))
                    WHERE id = ?
                    """,
                    (abatido_crediario, int(cliente_id)),
                )

                parcelas = conn.execute(
                    """
                    SELECT id, valor_original, valor_recebido
                    FROM contas_receber
                    WHERE cliente_id = ? AND status IN ('ABERTA', 'PARCIAL')
                    ORDER BY data_vencimento ASC, id ASC
                    """,
                    (int(cliente_id),),
                ).fetchall()

                para_baixar_cents = restante_abater_cents
                for p in parcelas:
                    if para_baixar_cents <= 0:
                        break
                    orig_c = round(float(p["valor_original"]) * 100)
                    rec_c = round(float(p["valor_recebido"]) * 100)
                    aberto_c = max(0, orig_c - rec_c)
                    if aberto_c <= 0:
                        continue

                    baixa_c = min(aberto_c, para_baixar_cents)
                    novo_rec_c = rec_c + baixa_c
                    novo_status = "PAGA" if novo_rec_c >= orig_c else "PARCIAL"

                    conn.execute(
                        """
                        UPDATE contas_receber
                        SET valor_recebido = ?,
                            status = ?,
                            data_recebimento = CASE WHEN ? = 'PAGA' THEN ? ELSE data_recebimento END
                        WHERE id = ?
                        """,
                        (round(novo_rec_c / 100, 2), novo_status, novo_status, agora, int(p["id"])),
                    )
                    para_baixar_cents -= baixa_c

            elif forma_norm == "DINHEIRO":
                if not sessao_caixa_id:
                    raise AuditoriaErro("Informe uma sessão de caixa aberta para ressarcimento em dinheiro.")
                sessao = conn.execute(
                    "SELECT id, status FROM caixas_sessoes WHERE id = ?",
                    (int(sessao_caixa_id),),
                ).fetchone()
                if not sessao or sessao["status"] != "ABERTA":
                    raise AuditoriaErro("Sessão de caixa fechada ou inexistente para devolução em dinheiro.")

                conn.execute(
                    """
                    INSERT INTO caixas_movimentos
                        (sessao_id, usuario_id, tipo, valor, motivo, criado_em)
                    VALUES (?, ?, 'SANGRIA', ?, ?, ?)
                    """,
                    (
                        int(sessao_caixa_id),
                        int(usuario_id),
                        valor_total_devolvido,
                        f"Devolução em dinheiro: {motivo_limpo}",
                        agora,
                    ),
                )

        return {
            "status": "CONCLUIDA",
            "forma_ressarcimento": forma_norm,
            "valor_total_devolvido": valor_total_devolvido,
            "abatido_crediario": abatido_crediario,
            "itens": itens_processados,
            "processado_em": agora,
        }

import hashlib
import json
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
        chave_idempotencia: str | None = None,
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
        if forma_norm == "CREDITO_LOJA":
            raise AuditoriaErro("Crédito de loja ainda não está configurado; escolha um ressarcimento suportado.")

        chave = str(chave_idempotencia or "").strip() or None
        if chave and len(chave) > 128:
            raise AuditoriaErro("A chave idempotente deve ter até 128 caracteres.")
        payload = {"usuario_id": int(usuario_id), "itens": itens, "forma_ressarcimento": forma_norm,
                   "motivo": motivo_limpo, "venda_origem_id": venda_origem_id,
                   "cliente_id": cliente_id, "sessao_caixa_id": sessao_caixa_id}
        try:
            payload_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                                      separators=(",", ":"), default=str).encode()).hexdigest()
        except (TypeError, ValueError) as exc:
            raise AuditoriaErro("Os dados da devolução não podem ser serializados.") from exc

        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        total_devolvido_cents = 0
        itens_processados: list[dict[str, Any]] = []

        with self.db.atomic_tx() as conn:
            if chave:
                anterior = conn.execute(
                    "SELECT payload_hash,resultado_json FROM devolucoes WHERE chave_idempotencia=?", (chave,)
                ).fetchone()
                if anterior:
                    if anterior["payload_hash"] != payload_hash:
                        raise AuditoriaErro("A chave idempotente já foi usada com dados diferentes.")
                    return json.loads(anterior["resultado_json"])

            autorizador_id = self.validar_pin_gerente(
                conn,
                pin_gerente=pin_gerente,
                acao="DEVOLUCAO_MERCADORIA",
                entidade="vendas" if venda_origem_id else "estoque_kardex",
                registro_id=str(venda_origem_id or "AVULSA"),
                detalhes=f"Forma: {forma_norm} | Motivo: {motivo_limpo}",
                usuario_operador_id=usuario_id,
            )
            cabecalho = conn.execute(
                """INSERT INTO devolucoes(venda_origem_id,usuario_id,autorizador_id,sessao_caixa_id,
                   forma_ressarcimento,motivo,chave_idempotencia,payload_hash,criado_em)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (venda_origem_id, int(usuario_id), autorizador_id, sessao_caixa_id, forma_norm,
                 motivo_limpo, chave, payload_hash, agora),
            )
            devolucao_id = int(cabecalho.lastrowid)
            qtd_reembolsada_nesta_operacao: dict[int, float] = {}
            centavos_reembolsados_nesta_operacao: dict[int, int] = {}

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
                    "SELECT id, descricao, preco_custo, preco_venda, estoque_atual, controla_lote_validade FROM produtos WHERE id = ?",
                    (produto_id,),
                ).fetchone()
                if not prod:
                    raise AuditoriaErro(f"Produto #{produto_id} não encontrado.")

                lote_devolucoes = []
                venda_item_id = None
                if venda_origem_id is not None:
                    venda = conn.execute("SELECT status FROM vendas WHERE id=?", (int(venda_origem_id),)).fetchone()
                    if not venda or venda["status"] != "FINALIZADA":
                        raise AuditoriaErro("A devolução vinculada exige uma venda FINALIZADA existente.")
                    venda_item_id = item.get("venda_item_id")
                    if venda_item_id is None:
                        linhas = conn.execute(
                            "SELECT id FROM venda_itens WHERE venda_id=? AND produto_id=? AND cancelado=0 ORDER BY id",
                            (int(venda_origem_id), produto_id),
                        ).fetchall()
                        if len(linhas) != 1:
                            raise AuditoriaErro("Informe venda_item_id quando a venda tiver mais de uma linha do produto.")
                        venda_item_id = int(linhas[0]["id"])
                    else:
                        try:
                            venda_item_id = int(venda_item_id)
                        except (TypeError, ValueError) as exc:
                            raise AuditoriaErro("venda_item_id inválido.") from exc
                    linha_vendida = conn.execute(
                        """SELECT quantidade,total_item,produto_id FROM venda_itens
                           WHERE id=? AND venda_id=? AND cancelado=0""",
                        (venda_item_id, int(venda_origem_id)),
                    ).fetchone()
                    if not linha_vendida or int(linha_vendida["produto_id"]) != produto_id:
                        raise AuditoriaErro("O item informado não pertence à venda de origem.")
                    qtd_original = float(linha_vendida["quantidade"])
                    if not math.isfinite(qtd_original) or qtd_original <= 0:
                        raise AuditoriaErro("Quantidade original de venda inválida.")
                    if bool(prod["controla_lote_validade"]):
                        alocacoes = conn.execute(
                            "SELECT lote_id,quantidade FROM venda_lotes WHERE venda_item_id=? ORDER BY lote_id",
                            (venda_item_id,),
                        ).fetchall()
                        if not alocacoes or abs(sum(float(a["quantidade"]) for a in alocacoes) - qtd_original) > 0.0001:
                            raise AuditoriaErro("Alocação de lote ausente ou inconsistente; devolução bloqueada para evitar ajuste agregado.")
                        restante_lote = qtd
                        for aloc in alocacoes:
                            ja_devolvido = conn.execute(
                                "SELECT COALESCE(SUM(quantidade),0) FROM devolucao_itens WHERE venda_item_id=? AND lote_id=?",
                                (venda_item_id, int(aloc["lote_id"])),
                            ).fetchone()[0]
                            capacidade = max(0.0, float(aloc["quantidade"]) - float(ja_devolvido or 0))
                            devolver_lote = min(capacidade, restante_lote)
                            if devolver_lote > 0:
                                lote_devolucoes.append((int(aloc["lote_id"]), devolver_lote))
                                restante_lote = round(restante_lote - devolver_lote, 4)
                            if restante_lote <= 0.0001:
                                break
                        if restante_lote > 0.0001:
                            raise AuditoriaErro("Não foi possível vincular a devolução às quantidades originais dos lotes.")
                    acumulado = conn.execute(
                        "SELECT COALESCE(SUM(quantidade),0) AS quantidade, COALESCE(SUM(valor_centavos),0) AS valor "
                        "FROM devolucao_itens WHERE venda_item_id=?", (venda_item_id,),
                    ).fetchone()
                    qtd_anterior = float(acumulado["quantidade"]) + qtd_reembolsada_nesta_operacao.get(venda_item_id, 0.0)
                    if qtd_anterior + qtd > qtd_original + 0.0001:
                        raise AuditoriaErro(f"A quantidade devolvida excede o que foi vendido no item #{venda_item_id}.")
                    valor_original_cents = int(round(float(linha_vendida["total_item"]) * 100))
                    valor_anterior_cents = int(acumulado["valor"]) + centavos_reembolsados_nesta_operacao.get(venda_item_id, 0)
                    valor_depois = int(round(valor_original_cents * (qtd_anterior + qtd) / qtd_original))
                    valor_item_cents = max(0, valor_depois - valor_anterior_cents)
                    qtd_reembolsada_nesta_operacao[venda_item_id] = qtd_reembolsada_nesta_operacao.get(venda_item_id, 0.0) + qtd
                    centavos_reembolsados_nesta_operacao[venda_item_id] = centavos_reembolsados_nesta_operacao.get(venda_item_id, 0) + valor_item_cents
                    preco_unit = round((valor_item_cents / 100) / qtd, 4)
                else:
                    if bool(prod["controla_lote_validade"]):
                        raise AuditoriaErro("Devolução avulsa de produto controlado por lote não é permitida; informe a venda de origem.")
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

                if lote_devolucoes:
                    saldo_corrente = round(float(prod["estoque_atual"]), 4)
                    centavos_restantes = valor_item_cents
                    for indice, (lote_id, qtd_lote) in enumerate(lote_devolucoes):
                        lote = conn.execute(
                            "SELECT quantidade_disponivel,custo_unitario FROM estoque_lotes WHERE id=? AND produto_id=?",
                            (lote_id, produto_id),
                        ).fetchone()
                        if not lote:
                            raise AuditoriaErro(f"Lote #{lote_id} da venda de origem não existe mais.")
                        centavos_lote = centavos_restantes if indice == len(lote_devolucoes) - 1 else int(round(valor_item_cents * qtd_lote / qtd))
                        centavos_lote = min(centavos_restantes, max(0, centavos_lote))
                        saldo_corrente = round(saldo_corrente + qtd_lote, 4)
                        conn.execute(
                            "UPDATE estoque_lotes SET quantidade_disponivel=ROUND(quantidade_disponivel+?,4) WHERE id=?",
                            (qtd_lote, lote_id),
                        )
                        conn.execute(
                            """INSERT INTO estoque_kardex(produto_id,tipo_movimento,quantidade,custo_unitario,saldo_apos,
                               referencia_tipo,referencia_id,observacao,criado_em,lote_id)
                               VALUES (?,'ENTRADA_DEVOLUCAO',?,?,?,'DEVOLUCAO',?,?,?,?)""",
                            (produto_id, qtd_lote, float(lote["custo_unitario"]), saldo_corrente, venda_origem_id,
                             f"{motivo_limpo} ({forma_norm})", agora, lote_id),
                        )
                        conn.execute(
                            """INSERT INTO devolucao_itens(devolucao_id,venda_item_id,produto_id,lote_id,quantidade,valor_centavos,criado_em)
                               VALUES (?,?,?,?,?,?,?)""",
                            (devolucao_id, venda_item_id, produto_id, lote_id, qtd_lote, centavos_lote, agora),
                        )
                        centavos_restantes -= centavos_lote
                else:
                    conn.execute(
                        """INSERT INTO estoque_kardex(produto_id,tipo_movimento,quantidade,custo_unitario,saldo_apos,
                           referencia_tipo,referencia_id,observacao,criado_em)
                           VALUES (?,'ENTRADA_DEVOLUCAO',?,?,?,'DEVOLUCAO',?,?,?)""",
                        (produto_id, qtd, custo_unit, novo_saldo_estoque, venda_origem_id,
                         f"{motivo_limpo} ({forma_norm})", agora),
                    )
                    conn.execute(
                        """INSERT INTO devolucao_itens(devolucao_id,venda_item_id,produto_id,lote_id,quantidade,valor_centavos,criado_em)
                           VALUES (?,?,?,NULL,?,?,?)""",
                        (devolucao_id, venda_item_id, produto_id, qtd, valor_item_cents, agora),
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

                parcelas = conn.execute(
                    """
                    SELECT id, valor_original, valor_recebido
                    FROM contas_receber
                    WHERE cliente_id = ? AND status IN ('ABERTA', 'PARCIAL')
                    ORDER BY data_vencimento ASC, id ASC
                    """,
                    (int(cliente_id),),
                ).fetchall()

                saldo_cliente_cents = round(float(cli["saldo_devedor"]) * 100)
                saldo_parcelas_cents = sum(
                    max(0, round(float(p["valor_original"]) * 100) - round(float(p["valor_recebido"]) * 100))
                    for p in parcelas
                )
                if saldo_cliente_cents != saldo_parcelas_cents:
                    raise AuditoriaErro("Saldo do cliente e parcelas em aberto divergem; reconcilie o crediário antes da devolução.")
                if total_devolvido_cents > saldo_parcelas_cents:
                    raise AuditoriaErro("O valor da devolução excede o saldo de crediário em aberto; escolha outro ressarcimento.")

                restante_abater_cents = total_devolvido_cents
                abatido_crediario = round(restante_abater_cents / 100, 2)
                conn.execute(
                    "UPDATE clientes SET saldo_devedor=ROUND(saldo_devedor-?,2) WHERE id=?",
                    (abatido_crediario, int(cliente_id)),
                )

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

            resultado = {
            "status": "CONCLUIDA",
            "devolucao_id": devolucao_id,
            "forma_ressarcimento": forma_norm,
            "valor_total_devolvido": valor_total_devolvido,
            "abatido_crediario": abatido_crediario,
            "itens": itens_processados,
            "processado_em": agora,
            }
            conn.execute(
                "UPDATE devolucoes SET valor_total_centavos=?,resultado_json=? WHERE id=?",
                (total_devolvido_cents, json.dumps(resultado, sort_keys=True, ensure_ascii=False), devolucao_id),
            )

        return resultado

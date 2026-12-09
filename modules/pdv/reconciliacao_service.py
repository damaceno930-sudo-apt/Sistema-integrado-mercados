"""Registro e conciliação auditável de vendas recusadas pelo PDV."""
from __future__ import annotations

import json
import hashlib
import re
from datetime import datetime

from modules.pdv.service import PdvConflict, PdvError


class ReconciliacaoError(Exception):
    def __init__(self, mensagem: str, status_code: int = 400):
        super().__init__(mensagem)
        self.status_code = status_code


class ReconciliacaoPdvService:
    MAX_PAYLOAD_BYTES = 262_144
    MAX_TEXTO = 500
    STATUS_VALIDOS = {"ABERTA", "CONCILIADA", "RESOLVIDA_SEM_REENVIO"}
    CAMPOS_PAYLOAD = {
        "uuid_local", "terminal_id", "sessao_caixa_id", "cpf_consumidor", "itens", "pagamentos",
        "total", "troco", "desconto_percentual",
    }
    CAMPOS_ITEM = {"produto_id", "codigo", "descricao", "quantidade", "preco_unitario"}

    def __init__(self, db, pdv_svc):
        self.db = db
        self.pdv_svc = pdv_svc

    @staticmethod
    def _agora() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _json(dados: dict) -> str:
        try:
            return json.dumps(dados, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            raise ReconciliacaoError("Payload não é JSON válido ou contém valores não finitos.")

    @staticmethod
    def _objeto_json(texto: str | None):
        return json.loads(texto) if texto else None

    @staticmethod
    def _texto_obrigatorio(valor, campo: str) -> str:
        texto = str(valor or "").strip()
        if not texto:
            raise ReconciliacaoError(f"Informe {campo}.")
        if len(texto) > ReconciliacaoPdvService.MAX_TEXTO:
            raise ReconciliacaoError(f"{campo.capitalize()} deve ter no máximo 500 caracteres.")
        return texto

    def _evento(self, conn, recusa_id: int, usuario_id, acao: str, justificativa=None, detalhes=None):
        conn.execute(
            """INSERT INTO pdv_vendas_recusadas_eventos
               (recusa_id, usuario_id, acao, justificativa, detalhes, criado_em)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (recusa_id, usuario_id, acao, justificativa, self._json(detalhes) if detalhes else None, self._agora()),
        )

    def registrar_recusa(self, operador_id: int, payload: dict, codigo_http: int, motivo: str) -> dict:
        """Registra a recusa do endpoint de finalização; chamadas repetidas são idempotentes."""
        if not isinstance(payload, dict):
            raise ReconciliacaoError("Payload recusado inválido.")
        uuid_local = str(payload.get("uuid_local") or "").strip()
        terminal_id = str(payload.get("terminal_id") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9-]{16,64}", uuid_local):
            raise ReconciliacaoError("Identificador da venda inválido; a recusa não pode ser conciliada.")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", terminal_id):
            raise ReconciliacaoError("Identificação do terminal inválida; a recusa não pode ser conciliada.")
        try:
            codigo_http = int(codigo_http)
        except (TypeError, ValueError):
            raise ReconciliacaoError("Código HTTP inválido.")
        if not 400 <= codigo_http < 500:
            raise ReconciliacaoError("Somente recusas definitivas do cliente podem ser registradas.")
        motivo = str(motivo or "Venda recusada pelo servidor.").strip()[: self.MAX_TEXTO]
        payload_json = self._json(payload)
        if len(payload_json.encode("utf-8")) > self.MAX_PAYLOAD_BYTES:
            raise ReconciliacaoError("Payload excede o limite de armazenamento para conciliação.")
        agora = self._agora()

        with self.db.atomic_tx() as conn:
            existente = conn.execute(
                "SELECT id, terminal_id, payload_original_json, status FROM pdv_vendas_recusadas WHERE uuid_local=?",
                (uuid_local,),
            ).fetchone()
            if existente:
                if existente["terminal_id"] != terminal_id or existente["payload_original_json"] != payload_json:
                    self._evento(
                        conn, int(existente["id"]), operador_id, "UUID_REUTILIZADO_COM_PAYLOAD_DIVERGENTE",
                        detalhes={
                            "codigo_http": codigo_http,
                            "motivo": motivo,
                            "terminal_recebido": terminal_id,
                            "sha256_payload_recebido": hashlib.sha256(payload_json.encode("utf-8")).hexdigest(),
                        },
                    )
                    return {
                        "id": int(existente["id"]), "status": existente["status"],
                        "duplicada": True, "divergencia_payload": True,
                    }
                self._evento(
                    conn, int(existente["id"]), operador_id, "RECUSA_REPETIDA",
                    detalhes={"codigo_http": codigo_http, "motivo": motivo},
                )
                return {"id": int(existente["id"]), "status": existente["status"], "duplicada": True}

            cursor = conn.execute(
                """INSERT INTO pdv_vendas_recusadas
                   (uuid_local, terminal_id, operador_id, payload_original_json, codigo_http_original,
                    motivo_original, status, criada_em, atualizada_em)
                   VALUES (?, ?, ?, ?, ?, ?, 'ABERTA', ?, ?)""",
                (uuid_local, terminal_id, int(operador_id), payload_json, codigo_http, motivo, agora, agora),
            )
            recusa_id = int(cursor.lastrowid)
            self._evento(
                conn, recusa_id, operador_id, "RECUSA_REGISTRADA",
                detalhes={"codigo_http": codigo_http, "motivo": motivo},
            )
            return {"id": recusa_id, "status": "ABERTA", "duplicada": False}

    def listar(self, status: str = "ABERTA", limite: int = 50, offset: int = 0) -> dict:
        status = str(status or "ABERTA").strip().upper()
        if status not in self.STATUS_VALIDOS | {"TODAS"}:
            raise ReconciliacaoError("Filtro de status inválido.")
        limite = max(1, min(int(limite), 100))
        offset = max(0, int(offset))
        where = "" if status == "TODAS" else "WHERE status=?"
        params = () if status == "TODAS" else (status,)
        with self.db.connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM pdv_vendas_recusadas {where}", params).fetchone()[0]
            rows = conn.execute(
                f"""SELECT id, uuid_local, terminal_id, operador_id, codigo_http_original,
                           motivo_original, motivo_ultima_tentativa, status, criada_em, atualizada_em,
                           resolvida_por, resolvida_em, venda_id, versao_correcao
                    FROM pdv_vendas_recusadas {where}
                    ORDER BY CASE status WHEN 'ABERTA' THEN 0 ELSE 1 END, criada_em, id
                    LIMIT ? OFFSET ?""",
                (*params, limite, offset),
            ).fetchall()
            return {"itens": [dict(row) for row in rows], "total": int(total), "limite": limite, "offset": offset}

    def obter(self, recusa_id: int) -> dict:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM pdv_vendas_recusadas WHERE id=?", (int(recusa_id),)).fetchone()
            if not row:
                raise ReconciliacaoError("Recusa não encontrada.", 404)
            dados = dict(row)
            dados["payload_original"] = self._objeto_json(dados.pop("payload_original_json"))
            dados["payload_corrigido"] = self._objeto_json(dados.pop("payload_corrigido_json"))
            dados["venda_existente"] = None
            if dados.get("venda_id") is not None:
                venda = conn.execute(
                    "SELECT id, uuid_local, terminal_id, total_liquido, troco, status, criado_em "
                    "FROM vendas WHERE id=?", (int(dados["venda_id"]),)
                ).fetchone()
                if venda:
                    venda_dados = dict(venda)
                    venda_dados["itens"] = [
                        dict(item) for item in conn.execute(
                            """SELECT vi.produto_id, COALESCE(p.descricao, 'Produto #' || vi.produto_id) AS descricao,
                                      vi.quantidade, vi.preco_unitario, vi.total_item
                               FROM venda_itens vi LEFT JOIN produtos p ON p.id=vi.produto_id
                               WHERE vi.venda_id=? ORDER BY vi.id""",
                            (int(dados["venda_id"]),),
                        ).fetchall()
                    ]
                    venda_dados["pagamentos"] = [
                        dict(pg) for pg in conn.execute(
                            "SELECT forma_pagamento, valor FROM venda_pagamentos WHERE venda_id=? ORDER BY id",
                            (int(dados["venda_id"]),),
                        ).fetchall()
                    ]
                    dados["venda_existente"] = venda_dados
            dados["eventos"] = [
                dict(evento) for evento in conn.execute(
                    "SELECT id, usuario_id, acao, justificativa, detalhes, criado_em "
                    "FROM pdv_vendas_recusadas_eventos WHERE recusa_id=? ORDER BY id",
                    (int(recusa_id),),
                ).fetchall()
            ]
            for evento in dados["eventos"]:
                evento["detalhes"] = self._objeto_json(evento["detalhes"])
            dados["correcoes"] = [
                {**dict(c), "payload": self._objeto_json(c["payload_json"])}
                for c in conn.execute(
                    "SELECT id, versao, usuario_id, justificativa, payload_json, criada_em "
                    "FROM pdv_vendas_recusadas_correcoes WHERE recusa_id=? ORDER BY versao",
                    (int(recusa_id),),
                ).fetchall()
            ]
            for correcao in dados["correcoes"]:
                correcao.pop("payload_json", None)
            return dados

    def _validar_correcao(self, payload: dict, original: dict) -> dict:
        if not isinstance(payload, dict):
            raise ReconciliacaoError("A correção deve ser um objeto JSON.")
        if payload.get("uuid_local") != original.get("uuid_local"):
            raise ReconciliacaoError("O UUID original é imutável e não pode ser alterado.")
        if payload.get("terminal_id") != original.get("terminal_id"):
            raise ReconciliacaoError("O terminal original é imutável e não pode ser alterado.")
        if set(payload) - self.CAMPOS_PAYLOAD:
            raise ReconciliacaoError("A correção contém campos não permitidos.")
        itens = payload.get("itens")
        pagamentos = payload.get("pagamentos")
        if not isinstance(itens, list) or not itens or len(itens) > 500:
            raise ReconciliacaoError("Informe de 1 a 500 itens na correção.")
        if not isinstance(pagamentos, list) or not pagamentos or len(pagamentos) > 20:
            raise ReconciliacaoError("Informe de 1 a 20 pagamentos na correção.")
        itens_limpos = []
        for item in itens:
            if not isinstance(item, dict) or set(item) - self.CAMPOS_ITEM:
                raise ReconciliacaoError("Há um item inválido ou com campos não permitidos.")
            if "produto_id" not in item or "quantidade" not in item:
                raise ReconciliacaoError("Cada item precisa informar produto_id e quantidade.")
            itens_limpos.append({k: item[k] for k in self.CAMPOS_ITEM if k in item})
        pagamentos_limpos = []
        for pagamento in pagamentos:
            if not isinstance(pagamento, dict) or set(pagamento) - {"forma_pagamento", "valor"}:
                raise ReconciliacaoError("Há um pagamento inválido ou com campos não permitidos.")
            if "forma_pagamento" not in pagamento or "valor" not in pagamento:
                raise ReconciliacaoError("Cada pagamento precisa informar forma_pagamento e valor.")
            pagamentos_limpos.append({"forma_pagamento": pagamento["forma_pagamento"], "valor": pagamento["valor"]})
        corrigido = {k: payload[k] for k in self.CAMPOS_PAYLOAD if k in payload and k not in {"itens", "pagamentos"}}
        corrigido["uuid_local"] = original["uuid_local"]
        corrigido["terminal_id"] = original["terminal_id"]
        corrigido["itens"] = itens_limpos
        corrigido["pagamentos"] = pagamentos_limpos
        serializado = self._json(corrigido)
        if len(serializado.encode("utf-8")) > self.MAX_PAYLOAD_BYTES:
            raise ReconciliacaoError("Payload corrigido excede o limite permitido.")
        return corrigido

    def corrigir(self, recusa_id: int, usuario_id: int, payload: dict, justificativa: str) -> dict:
        justificativa = self._texto_obrigatorio(justificativa, "a justificativa da correção")
        agora = self._agora()
        with self.db.atomic_tx() as conn:
            row = conn.execute("SELECT * FROM pdv_vendas_recusadas WHERE id=?", (int(recusa_id),)).fetchone()
            if not row:
                raise ReconciliacaoError("Recusa não encontrada.", 404)
            if row["status"] != "ABERTA":
                raise ReconciliacaoError("Somente uma recusa aberta pode ser corrigida.", 409)
            original = self._objeto_json(row["payload_original_json"])
            corrigido = self._validar_correcao(payload, original)
            versao = int(row["versao_correcao"]) + 1
            conn.execute(
                """INSERT INTO pdv_vendas_recusadas_correcoes
                   (recusa_id, versao, usuario_id, justificativa, payload_json, criada_em)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (int(recusa_id), versao, int(usuario_id), justificativa, self._json(corrigido), agora),
            )
            conn.execute(
                """UPDATE pdv_vendas_recusadas SET payload_corrigido_json=?, versao_correcao=?, atualizada_em=?
                   WHERE id=?""",
                (self._json(corrigido), versao, agora, int(recusa_id)),
            )
            self._evento(conn, int(recusa_id), usuario_id, "CORRECAO_SALVA", justificativa, {"versao": versao})
            return {"id": int(recusa_id), "status": "ABERTA", "versao_correcao": versao}

    @staticmethod
    def _payload_compativel_com_venda(conn, venda_id: int, payload: dict) -> bool:
        """Detecta se um UUID já usado aponta para a mesma venda, não para um conteúdo alterado."""
        venda = conn.execute(
            "SELECT terminal_id, sessao_caixa_id, desconto_percentual, troco FROM vendas WHERE id=?", (int(venda_id),)
        ).fetchone()
        if not venda or str(venda["terminal_id"]) != str(payload.get("terminal_id")):
            return False
        try:
            itens_esperados = sorted(
                (int(item["produto_id"]), round(float(item["quantidade"]), 4)) for item in payload["itens"]
            )
            itens_registrados = sorted(
                (int(item["produto_id"]), round(float(item["quantidade"]), 4))
                for item in conn.execute("SELECT produto_id, quantidade FROM venda_itens WHERE venda_id=?", (int(venda_id),))
            )
            pagamentos_esperados = sorted(
                (str(p["forma_pagamento"]).strip().upper(), int(round(float(p["valor"]) * 100)))
                for p in payload["pagamentos"]
            )
            pagamentos_registrados = sorted(
                (str(p["forma_pagamento"]).strip().upper(), int(round(float(p["valor"]) * 100)))
                for p in conn.execute("SELECT forma_pagamento, valor FROM venda_pagamentos WHERE venda_id=?", (int(venda_id),))
            )
            desconto = float(payload.get("desconto_percentual", 0) or 0)
            troco_cent = int(round(float(payload.get("troco", 0) or 0) * 100))
        except (KeyError, TypeError, ValueError, OverflowError):
            return False
        return (
            itens_esperados == itens_registrados
            and pagamentos_esperados == pagamentos_registrados
            and (payload.get("sessao_caixa_id") is None or int(venda["sessao_caixa_id"] or 0) == int(payload["sessao_caixa_id"]))
            and abs(desconto - float(venda["desconto_percentual"])) < 1e-7
            and troco_cent == int(round(float(venda["troco"]) * 100))
        )

    def reprocessar(self, recusa_id: int, usuario_id: int, justificativa: str) -> dict:
        justificativa = self._texto_obrigatorio(justificativa, "a justificativa do reenvio")
        agora = self._agora()
        try:
            with self.db.atomic_tx() as conn:
                row = conn.execute("SELECT * FROM pdv_vendas_recusadas WHERE id=?", (int(recusa_id),)).fetchone()
                if not row:
                    raise ReconciliacaoError("Recusa não encontrada.", 404)
                if row["status"] != "ABERTA":
                    raise ReconciliacaoError("Somente uma recusa aberta pode ser reenviada.", 409)
                bruto = row["payload_corrigido_json"] or row["payload_original_json"]
                payload = self._objeto_json(bruto)
                operador_id = int(row["operador_id"] or usuario_id)
                resultado = self.pdv_svc.finalizar_venda(operador_id, payload, conn=conn)
                if resultado.get("duplicada") and not self._payload_compativel_com_venda(
                    conn, int(resultado["venda_id"]), payload
                ):
                    motivo = "Já existe uma venda com este UUID, mas o conteúdo não corresponde ao payload reenviado. A venda existente não foi alterada."
                    conn.execute(
                        """UPDATE pdv_vendas_recusadas SET venda_id=?, motivo_ultima_tentativa=?, atualizada_em=?
                           WHERE id=? AND status='ABERTA'""",
                        (int(resultado["venda_id"]), motivo, self._agora(), int(recusa_id)),
                    )
                    self._evento(
                        conn, int(recusa_id), usuario_id, "UUID_EXISTENTE_CONTEUDO_DIVERGENTE", justificativa,
                        {"venda_id": int(resultado["venda_id"])},
                    )
                    return {
                        "status": "ABERTA", "recusa_id": int(recusa_id), "venda_id": int(resultado["venda_id"]),
                        "duplicada": True, "divergencia_payload": True, "erro": motivo,
                    }
                conn.execute(
                    """UPDATE pdv_vendas_recusadas
                       SET status='CONCILIADA', venda_id=?, resolvida_por=?, resolvida_em=?,
                           justificativa_resolucao=?, motivo_ultima_tentativa=NULL, atualizada_em=?
                       WHERE id=? AND status='ABERTA'""",
                    (int(resultado["venda_id"]), int(usuario_id), agora, justificativa, agora, int(recusa_id)),
                )
                self._evento(
                    conn, int(recusa_id), usuario_id,
                    "REENVIO_DUPLICADO_JA_REGISTRADO" if resultado.get("duplicada") else "REENVIO_CONCILIADO",
                    justificativa, {"venda_id": int(resultado["venda_id"]), "duplicada": bool(resultado.get("duplicada"))},
                )
                return {**resultado, "status": "CONCILIADA", "recusa_id": int(recusa_id)}
        except PdvConflict as exc:
            with self.db.atomic_tx() as conn:
                row = conn.execute(
                    "SELECT id,status FROM pdv_vendas_recusadas WHERE id=?", (int(recusa_id),)
                ).fetchone()
                if row and row["status"] == "ABERTA":
                    motivo = str(exc)[: self.MAX_TEXTO]
                    conn.execute(
                        """UPDATE pdv_vendas_recusadas SET venda_id=?, motivo_ultima_tentativa=?, atualizada_em=?
                           WHERE id=?""",
                        (exc.venda_id, motivo, self._agora(), int(recusa_id)),
                    )
                    self._evento(
                        conn, int(recusa_id), usuario_id, "UUID_EXISTENTE_CONTEUDO_DIVERGENTE",
                        justificativa, {"venda_id": exc.venda_id},
                    )
            return {
                "status": "ABERTA", "recusa_id": int(recusa_id), "venda_id": exc.venda_id,
                "duplicada": True, "divergencia_payload": True, "erro": str(exc),
            }
        except PdvError as exc:
            with self.db.atomic_tx() as conn:
                row = conn.execute("SELECT id, status FROM pdv_vendas_recusadas WHERE id=?", (int(recusa_id),)).fetchone()
                if row and row["status"] == "ABERTA":
                    conn.execute(
                        "UPDATE pdv_vendas_recusadas SET motivo_ultima_tentativa=?, atualizada_em=? WHERE id=?",
                        (str(exc)[: self.MAX_TEXTO], self._agora(), int(recusa_id)),
                    )
                    self._evento(conn, int(recusa_id), usuario_id, "REENVIO_RECUSADO", justificativa, {"motivo": str(exc)[: self.MAX_TEXTO]})
            raise ReconciliacaoError(str(exc), 400)

    def encerrar(self, recusa_id: int, usuario_id: int, justificativa: str) -> dict:
        justificativa = self._texto_obrigatorio(justificativa, "a justificativa do encerramento")
        agora = self._agora()
        with self.db.atomic_tx() as conn:
            row = conn.execute("SELECT status FROM pdv_vendas_recusadas WHERE id=?", (int(recusa_id),)).fetchone()
            if not row:
                raise ReconciliacaoError("Recusa não encontrada.", 404)
            if row["status"] != "ABERTA":
                raise ReconciliacaoError("Somente uma recusa aberta pode ser encerrada.", 409)
            conn.execute(
                """UPDATE pdv_vendas_recusadas SET status='RESOLVIDA_SEM_REENVIO', resolvida_por=?,
                   resolvida_em=?, justificativa_resolucao=?, atualizada_em=? WHERE id=?""",
                (int(usuario_id), agora, justificativa, agora, int(recusa_id)),
            )
            self._evento(conn, int(recusa_id), usuario_id, "ENCERRADA_SEM_REENVIO", justificativa)
            return {"id": int(recusa_id), "status": "RESOLVIDA_SEM_REENVIO"}

    def marcar_venda_registrada(self, conn, usuario_id: int, uuid_local: str, venda_id: int) -> None:
        """Fecha recusa aberta se o PDV concluir depois, inclusive após uma resposta perdida."""
        agora = self._agora()
        row = conn.execute(
            "SELECT id FROM pdv_vendas_recusadas WHERE uuid_local=? AND status<>'CONCILIADA'", (uuid_local,)
        ).fetchone()
        if not row:
            return
        conn.execute(
            """UPDATE pdv_vendas_recusadas SET status='CONCILIADA', venda_id=?, resolvida_por=?,
               resolvida_em=?, justificativa_resolucao='Venda registrada pelo PDV após a recusa.', atualizada_em=?
               WHERE id=? AND status<>'CONCILIADA'""",
            (int(venda_id), int(usuario_id), agora, agora, int(row["id"])),
        )
        self._evento(conn, int(row["id"]), usuario_id, "VENDA_REGISTRADA_APOS_RECUSA", detalhes={"venda_id": int(venda_id)})

"""Regras transacionais para sessões de caixa por terminal e operador."""
from __future__ import annotations

import json
import math
import re
from datetime import datetime
from typing import Any

from database.db_manager import DatabaseManager


class CaixaError(Exception):
    """Erro de regra de negócio do ciclo de caixa."""


class CaixaService:
    FORMAS = ("DINHEIRO", "PIX", "DEBITO", "CREDITO", "VOUCHER")

    def __init__(self, db: DatabaseManager):
        self.db = db

    @staticmethod
    def _agora() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _centavos(valor: Any, campo: str) -> int:
        try:
            numero = float(valor)
        except (TypeError, ValueError) as exc:
            raise CaixaError(f"{campo} deve ser numérico.") from exc
        if not math.isfinite(numero) or numero < 0:
            raise CaixaError(f"{campo} deve ser um valor finito e não negativo.")
        return int(round(numero * 100))

    @staticmethod
    def _validar_terminal(terminal_id: str) -> str:
        terminal = str(terminal_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", terminal):
            raise CaixaError("Identificação do terminal inválida.")
        return terminal

    def abrir(self, terminal_id: str, operador_id: int, valor_abertura: Any = 0) -> dict[str, Any]:
        terminal = self._validar_terminal(terminal_id)
        abertura_cent = self._centavos(valor_abertura, "O valor de abertura")
        agora = self._agora()
        with self.db.atomic_tx() as conn:
            existente = conn.execute(
                "SELECT id FROM caixas_sessoes WHERE terminal_id=? AND operador_id=? AND status='ABERTA'",
                (terminal, int(operador_id)),
            ).fetchone()
            if existente:
                raise CaixaError(f"Já existe sessão aberta para este operador e terminal (sessão #{int(existente['id'])}).")
            cursor = conn.execute(
                """INSERT INTO caixas_sessoes
                   (terminal_id,operador_id,valor_abertura,status,aberto_em,totais_esperados_json)
                   VALUES (?,?,?,'ABERTA',?,'{}')""",
                (terminal, int(operador_id), abertura_cent / 100, agora),
            )
            return {"sessao_caixa_id": int(cursor.lastrowid), "terminal_id": terminal,
                    "operador_id": int(operador_id), "valor_abertura": abertura_cent / 100,
                    "status": "ABERTA", "aberto_em": agora}

    def sessao_atual(self, terminal_id: str, operador_id: int) -> dict[str, Any] | None:
        terminal = self._validar_terminal(terminal_id)
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM caixas_sessoes WHERE terminal_id=? AND operador_id=? AND status='ABERTA'",
                (terminal, int(operador_id)),
            ).fetchone()
            if not row:
                return None
            dados = dict(row)
            dados["totais_esperados"] = self._totais_esperados(conn, int(row["id"]))
            return dados

    def validar_sessao_venda(
        self, conn, sessao_id: int | None, terminal_id: str, operador_id: int
    ) -> int:
        """Resolve a sessão aberta correta; nunca escolhe outra sessão se a informada divergir."""
        terminal = self._validar_terminal(terminal_id)
        if sessao_id is None:
            row = conn.execute(
                "SELECT id FROM caixas_sessoes WHERE terminal_id=? AND operador_id=? AND status='ABERTA'",
                (terminal, int(operador_id)),
            ).fetchone()
        else:
            row = conn.execute(
                """SELECT id FROM caixas_sessoes
                   WHERE id=? AND terminal_id=? AND operador_id=? AND status='ABERTA'""",
                (int(sessao_id), terminal, int(operador_id)),
            ).fetchone()
        if not row:
            raise CaixaError("Não há sessão de caixa aberta correspondente. Abra o caixa ou revise a sessão original da venda offline.")
        return int(row["id"])

    def registrar_movimento(
        self, sessao_id: int, usuario_id: int, tipo: str, valor: Any, motivo: str
    ) -> dict[str, Any]:
        tipo_norm = str(tipo or "").strip().upper()
        if tipo_norm not in {"REFORCO", "SANGRIA"}:
            raise CaixaError("Tipo de movimento inválido.")
        valor_cent = self._centavos(valor, "O valor do movimento")
        if valor_cent <= 0:
            raise CaixaError("O valor do movimento deve ser maior que zero.")
        texto = str(motivo or "").strip()
        if not texto or len(texto) > 500:
            raise CaixaError("Informe o motivo do movimento (até 500 caracteres).")
        agora = self._agora()
        with self.db.atomic_tx() as conn:
            sessao = conn.execute(
                "SELECT id,status FROM caixas_sessoes WHERE id=? AND operador_id=?",
                (int(sessao_id), int(usuario_id)),
            ).fetchone()
            if not sessao or sessao["status"] != "ABERTA":
                raise CaixaError("Sessão inexistente, de outro operador ou já fechada.")
            cursor = conn.execute(
                """INSERT INTO caixas_movimentos(sessao_id,usuario_id,tipo,valor,motivo,criado_em)
                   VALUES (?,?,?,?,?,?)""",
                (int(sessao_id), int(usuario_id), tipo_norm, valor_cent / 100, texto, agora),
            )
            return {"movimento_id": int(cursor.lastrowid), "sessao_caixa_id": int(sessao_id),
                    "tipo": tipo_norm, "valor": valor_cent / 100, "criado_em": agora}

    def _totais_esperados(self, conn, sessao_id: int) -> dict[str, float]:
        sessao = conn.execute(
            "SELECT valor_abertura FROM caixas_sessoes WHERE id=?", (int(sessao_id),)
        ).fetchone()
        if not sessao:
            raise CaixaError("Sessão de caixa não encontrada.")
        totais_cent = {forma: 0 for forma in self.FORMAS}
        pagamentos = conn.execute(
            """SELECT p.forma_pagamento, SUM(ROUND(p.valor * 100)) AS centavos
               FROM venda_pagamentos p JOIN vendas v ON v.id=p.venda_id
               WHERE v.sessao_caixa_id=? AND v.status='FINALIZADA'
               GROUP BY p.forma_pagamento""",
            (int(sessao_id),),
        ).fetchall()
        for row in pagamentos:
            forma = str(row["forma_pagamento"]).upper()
            if forma in totais_cent:
                totais_cent[forma] += int(row["centavos"] or 0)
        abertura_cent = self._centavos(sessao["valor_abertura"], "Abertura")
        movimentos = conn.execute(
            "SELECT tipo, SUM(ROUND(valor * 100)) AS centavos FROM caixas_movimentos WHERE sessao_id=? GROUP BY tipo",
            (int(sessao_id),),
        ).fetchall()
        for row in movimentos:
            valor_cent = int(row["centavos"] or 0)
            if str(row["tipo"]).upper() == "REFORCO":
                abertura_cent += valor_cent
            elif str(row["tipo"]).upper() == "SANGRIA":
                abertura_cent -= valor_cent
        totais_cent["DINHEIRO"] += abertura_cent
        return {forma: round(cent / 100, 2) for forma, cent in totais_cent.items()}

    @staticmethod
    def _validar_pin_gerente(conn, db: DatabaseManager, pin: str, operador_id: int) -> int:
        pin = str(pin or "").strip()
        if not pin:
            raise CaixaError("A divergência exige autorização de gerente ou administrador.")
        autorizadores = conn.execute(
            """SELECT id,pin_gerente_hash,pin_gerente_salt FROM usuarios
               WHERE ativo=1 AND UPPER(perfil) IN ('ADMIN','GERENTE')
                 AND pin_gerente_hash IS NOT NULL AND pin_gerente_salt IS NOT NULL"""
        ).fetchall()
        for row in autorizadores:
            if db.verify_secret(pin, row["pin_gerente_hash"], row["pin_gerente_salt"]):
                return int(row["id"])
        raise CaixaError("PIN de gerente/administrador inválido.")

    def fechar(
        self, sessao_id: int, usuario_id: int, contagens: dict[str, Any], justificativa: str = "", pin_gerente: str = ""
    ) -> dict[str, Any]:
        if not isinstance(contagens, dict):
            raise CaixaError("Informe a contagem por meio de pagamento.")
        contagens_cent = {forma: self._centavos(contagens.get(forma, 0), f"Contagem de {forma}") for forma in self.FORMAS}
        justificativa = str(justificativa or "").strip()
        if len(justificativa) > 500:
            raise CaixaError("A justificativa deve ter até 500 caracteres.")
        agora = self._agora()
        with self.db.atomic_tx() as conn:
            sessao = conn.execute(
                "SELECT * FROM caixas_sessoes WHERE id=? AND operador_id=? AND status='ABERTA'",
                (int(sessao_id), int(usuario_id)),
            ).fetchone()
            if not sessao:
                raise CaixaError("Sessão aberta do operador não encontrada.")
            esperado = self._totais_esperados(conn, int(sessao_id))
            esperado_cent = {k: int(round(v * 100)) for k, v in esperado.items()}
            divergencias = {k: contagens_cent[k] - esperado_cent[k] for k in self.FORMAS if contagens_cent[k] != esperado_cent[k]}
            autorizador_id = None
            if divergencias:
                if not justificativa:
                    raise CaixaError("Informe a justificativa obrigatória para a divergência de caixa.")
                autorizador_id = self._validar_pin_gerente(conn, self.db, pin_gerente, int(usuario_id))
                conn.execute(
                    """INSERT INTO logs_auditoria(usuario_id,autorizador_id,acao,entidade,registro_id,detalhes)
                       VALUES (?,?, 'CAIXA_FECHADO_COM_DIVERGENCIA','caixas_sessoes',?,?)""",
                    (int(usuario_id), autorizador_id, str(sessao_id), json.dumps({"divergencias_centavos": divergencias}, sort_keys=True)),
                )
            informados = {k: round(v / 100, 2) for k, v in contagens_cent.items()}
            quebra_dinheiro = round(divergencias.get("DINHEIRO", 0) / 100, 2)
            total_informado = round(sum(contagens_cent.values()) / 100, 2)
            total_esperado = round(sum(esperado_cent.values()) / 100, 2)
            atualizado = conn.execute(
                """UPDATE caixas_sessoes SET status='FECHADA', fechado_em=?, fechado_por=?, autorizador_id=?,
                   valor_informado_fechamento=?, valor_esperado_dinheiro=?, quebra_caixa=?,
                   totais_esperados_json=?, totais_informados_json=?, justificativa_fechamento=?
                   WHERE id=? AND status='ABERTA'""",
                (agora, int(usuario_id), autorizador_id, informados["DINHEIRO"], esperado["DINHEIRO"],
                 quebra_dinheiro, json.dumps(esperado, sort_keys=True), json.dumps(informados, sort_keys=True),
                 justificativa or None, int(sessao_id)),
            )
            if atualizado.rowcount != 1:
                raise CaixaError("A sessão foi alterada por outra operação; atualize e tente novamente.")
            conn.execute(
                """INSERT INTO logs_auditoria(usuario_id,autorizador_id,acao,entidade,registro_id,detalhes)
                   VALUES (?,?,'CAIXA_FECHADO','caixas_sessoes',?,?)""",
                (int(usuario_id), autorizador_id, str(sessao_id), json.dumps({"totais_esperados": esperado, "totais_informados": informados}, sort_keys=True)),
            )
            return {"sessao_caixa_id": int(sessao_id), "status": "FECHADA", "totais_esperados": esperado,
                    "totais_informados": informados, "divergencias": {k: round(v / 100, 2) for k, v in divergencias.items()},
                    "autorizador_id": autorizador_id, "fechado_em": agora}

    def obter_relatorio_fechamento(self, sessao_id: int, usuario_id: int, perfil: str = "OPERADOR") -> dict[str, Any]:
        """Recupera o fechamento sem recalcular nem alterar a sessão encerrada."""
        with self.db.connect() as conn:
            sessao = conn.execute(
                """SELECT s.*, u.nome AS operador_nome, f.nome AS fechador_nome, a.nome AS autorizador_nome
                   FROM caixas_sessoes s
                   JOIN usuarios u ON u.id=s.operador_id
                   LEFT JOIN usuarios f ON f.id=s.fechado_por
                   LEFT JOIN usuarios a ON a.id=s.autorizador_id
                   WHERE s.id=?""",
                (int(sessao_id),),
            ).fetchone()
            if not sessao:
                raise CaixaError("Sessão de caixa não encontrada.")
            if sessao["status"] != "FECHADA" or not sessao["fechado_em"]:
                raise CaixaError("O relatório fica disponível após o fechamento da sessão.")
            if int(sessao["operador_id"]) != int(usuario_id) and str(perfil).upper() not in {"ADMIN", "GERENTE"}:
                raise CaixaError("Somente o operador da sessão ou um gerente pode consultar este fechamento.")
            movimentos = conn.execute(
                """SELECT m.tipo,m.valor,m.motivo,m.criado_em,u.nome AS usuario_nome
                   FROM caixas_movimentos m JOIN usuarios u ON u.id=m.usuario_id
                   WHERE m.sessao_id=? ORDER BY m.id""",
                (int(sessao_id),),
            ).fetchall()
            vendas = conn.execute(
                """SELECT COUNT(*) AS quantidade,COALESCE(SUM(total_liquido),0) AS total
                   FROM vendas WHERE sessao_caixa_id=? AND status='FINALIZADA'""",
                (int(sessao_id),),
            ).fetchone()
        try:
            esperados = json.loads(sessao["totais_esperados_json"] or "{}")
            informados = json.loads(sessao["totais_informados_json"] or "{}")
        except (TypeError, json.JSONDecodeError) as exc:
            raise CaixaError("Os dados persistidos do fechamento estão inválidos.") from exc
        return {
            "tipo": "RELATORIO_FECHAMENTO_NAO_FISCAL",
            "sessao_caixa_id": int(sessao["id"]),
            "terminal_id": sessao["terminal_id"],
            "operador_id": int(sessao["operador_id"]),
            "operador_nome": sessao["operador_nome"],
            "aberto_em": sessao["aberto_em"],
            "fechado_em": sessao["fechado_em"],
            "fechador_nome": sessao["fechador_nome"],
            "autorizador_nome": sessao["autorizador_nome"],
            "valor_abertura": round(float(sessao["valor_abertura"]), 2),
            "totais_esperados": esperados,
            "totais_informados": informados,
            "justificativa": sessao["justificativa_fechamento"],
            "vendas_quantidade": int(vendas["quantidade"]),
            "vendas_total": round(float(vendas["total"]), 2),
            "movimentos": [dict(m) for m in movimentos],
        }

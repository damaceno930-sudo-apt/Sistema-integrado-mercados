import hashlib
import json
import math
from datetime import datetime
from typing import Any
from database.db_manager import DatabaseManager


class FinanceiroError(Exception):
    """Erro de regra de negócio no módulo financeiro."""


class FinanceiroService:
    """Serviço de contas a pagar/receber; valores persistidos no legado em reais."""
    MAX_PARCELAS = 120

    def __init__(self, db: DatabaseManager):
        self.db = db

    @staticmethod
    def _valor_monetario_em_centavos(valor: Any, rotulo: str) -> int:
        try:
            numero = float(valor)
        except (TypeError, ValueError) as exc:
            raise FinanceiroError(f"{rotulo} deve ser um número.") from exc
        if not math.isfinite(numero):
            raise FinanceiroError(f"{rotulo} deve ser um número finito.")
        cents = round(numero * 100)
        if abs(numero * 100 - cents) > 1e-7:
            raise FinanceiroError(f"{rotulo} deve ter no máximo duas casas decimais.")
        return cents

    @staticmethod
    def _chave(chave: str | None) -> str | None:
        if chave is None or not str(chave).strip():
            return None
        chave = str(chave).strip()
        if len(chave) > 128:
            raise FinanceiroError("A chave idempotente deve ter até 128 caracteres.")
        return chave

    @staticmethod
    def _hash(payload: dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()

    def criar_conta_pagar(self, fornecedor_nome: str, valor_total: float, data_vencimento_base: str,
                          total_parcelas: int = 1, documento_ref: str | None = None,
                          categoria: str = "MERCADORIA", usuario_id: int | None = None,
                          chave_idempotencia: str | None = None) -> list[dict[str, Any]]:
        fornecedor = (fornecedor_nome or "").strip()
        if not fornecedor:
            raise FinanceiroError("Informe o nome do fornecedor.")
        total_cents = self._valor_monetario_em_centavos(valor_total, "O valor da conta a pagar")
        if total_cents <= 0:
            raise FinanceiroError("O valor da conta a pagar deve ser maior que zero.")
        try:
            parcelas_qtd = int(total_parcelas)
        except (TypeError, ValueError) as exc:
            raise FinanceiroError("O número de parcelas deve ser um inteiro.") from exc
        if parcelas_qtd < 1 or parcelas_qtd > self.MAX_PARCELAS:
            raise FinanceiroError(f"O número de parcelas deve estar entre 1 e {self.MAX_PARCELAS}.")
        try:
            datetime.strptime(data_vencimento_base, "%Y-%m-%d")
        except (TypeError, ValueError) as exc:
            raise FinanceiroError("Data de vencimento inválida. Use YYYY-MM-DD.") from exc
        base, resto = divmod(total_cents, parcelas_qtd)
        categoria_norm = (categoria or "MERCADORIA").strip().upper()
        documento = (documento_ref or "").strip() or None
        chave = self._chave(chave_idempotencia)
        payload_hash = self._hash({"tipo": "PAGAR", "fornecedor": fornecedor, "valor_centavos": total_cents,
                                   "vencimento": data_vencimento_base, "parcelas": parcelas_qtd,
                                   "documento_ref": documento, "categoria": categoria_norm, "usuario_id": usuario_id})
        if chave and usuario_id is None:
            raise FinanceiroError("O usuário autenticado é obrigatório para criação idempotente.")
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        titulos = []
        with self.db.atomic_tx() as conn:
            if chave:
                anterior = conn.execute("SELECT tipo_conta,payload_hash,resultado_json FROM financeiro_criacoes WHERE chave_idempotencia=?", (chave,)).fetchone()
                if anterior:
                    if anterior["tipo_conta"] != "PAGAR" or anterior["payload_hash"] != payload_hash:
                        raise FinanceiroError("A chave idempotente já foi usada com dados diferentes.")
                    return json.loads(anterior["resultado_json"])
            for idx in range(1, parcelas_qtd + 1):
                cents = base + (1 if idx <= resto else 0)
                row = conn.execute("""INSERT INTO contas_pagar
                    (fornecedor_nome,documento_ref,categoria,numero_parcela,total_parcelas,valor_original,valor_pago,data_vencimento,status,criado_em)
                    VALUES (?,?,?,?,?,?,0,date(?,?), 'ABERTA',?)
                    RETURNING id,numero_parcela,total_parcelas,valor_original,data_vencimento,status""",
                    (fornecedor, documento, categoria_norm, idx, parcelas_qtd,
                     cents / 100, data_vencimento_base, f"+{(idx - 1) * 30} days", agora)).fetchone()
                titulos.append(dict(row))
            if usuario_id is not None:
                conn.execute(
                    """INSERT INTO logs_auditoria(usuario_id,acao,entidade,registro_id,detalhes,criado_em)
                       VALUES (?,'CRIAR_CONTAS_A_PAGAR','contas_pagar',?,?,?)""",
                    (int(usuario_id), ",".join(str(t["id"]) for t in titulos),
                     f"Fornecedor: {fornecedor}; total em centavos: {total_cents}; parcelas: {parcelas_qtd}", agora),
                )
            if chave:
                conn.execute(
                    "INSERT INTO financeiro_criacoes(tipo_conta,chave_idempotencia,payload_hash,usuario_id,resultado_json,criado_em) VALUES('PAGAR',?,?,?,?,?)",
                    (chave, payload_hash, int(usuario_id), json.dumps(titulos, sort_keys=True), agora),
                )
        return titulos

    def baixar_conta_pagar(self, conta_pagar_id: int, valor_pago: float, usuario_id: int | None = None,
                            chave_idempotencia: str | None = None) -> dict[str, Any]:
        cents = self._valor_monetario_em_centavos(valor_pago, "O valor pago")
        if cents <= 0:
            raise FinanceiroError("O valor pago deve ser maior que zero.")
        chave = self._chave(chave_idempotencia)
        payload = {"conta_pagar_id": int(conta_pagar_id), "valor_centavos": cents, "usuario_id": usuario_id}
        digest = self._hash(payload)
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.db.atomic_tx() as conn:
            if chave:
                old = conn.execute("SELECT payload_hash,resultado_json FROM financeiro_movimentos_ap WHERE chave_idempotencia=?", (chave,)).fetchone()
                if old:
                    if old["payload_hash"] != digest:
                        raise FinanceiroError("A chave idempotente já foi usada com conteúdo diferente.")
                    return json.loads(old["resultado_json"])
            conta = conn.execute("SELECT * FROM contas_pagar WHERE id=?", (int(conta_pagar_id),)).fetchone()
            if not conta:
                raise FinanceiroError(f"Conta a pagar #{conta_pagar_id} não encontrada.")
            original = self._valor_monetario_em_centavos(conta["valor_original"], "Valor original")
            pago = self._valor_monetario_em_centavos(conta["valor_pago"], "Valor pago acumulado")
            if cents > original - pago:
                raise FinanceiroError("Valor maior que o saldo da conta.")
            novo = pago + cents
            status = "PAGA" if novo == original else "PARCIAL"
            resultado = {"conta_pagar_id": int(conta_pagar_id), "valor_pago_acumulado": novo / 100,
                         "saldo_restante": (original - novo) / 100, "status": status}
            conn.execute("UPDATE contas_pagar SET valor_pago=?,status=?,data_pagamento=CASE WHEN ?='PAGA' THEN ? ELSE data_pagamento END WHERE id=?",
                         (novo / 100, status, status, agora, int(conta_pagar_id)))
            conn.execute("INSERT INTO financeiro_movimentos_ap(conta_pagar_id,valor_centavos,usuario_id,criado_em,chave_idempotencia,payload_hash,resultado_json) VALUES (?,?,?,?,?,?,?)",
                         (int(conta_pagar_id), cents, usuario_id, agora, chave, digest, json.dumps(resultado, sort_keys=True)))
            return resultado

    pagar_conta = baixar_conta_pagar

    def criar_conta_receber(self, cliente_id: int, valor_total: float, data_vencimento_base: str,
                            total_parcelas: int = 1, venda_id: int | None = None,
                            usuario_id: int | None = None, chave_idempotencia: str | None = None) -> list[dict[str, Any]]:
        total = self._valor_monetario_em_centavos(valor_total, "O valor da conta a receber")
        if total <= 0:
            raise FinanceiroError("O valor da conta a receber deve ser maior que zero.")
        try:
            n = int(total_parcelas)
            datetime.strptime(data_vencimento_base, "%Y-%m-%d")
        except (TypeError, ValueError) as exc:
            raise FinanceiroError("Parcelamento ou data de vencimento inválidos.") from exc
        if n < 1 or n > self.MAX_PARCELAS:
            raise FinanceiroError(f"O número de parcelas deve estar entre 1 e {self.MAX_PARCELAS}.")
        base, resto = divmod(total, n)
        chave = self._chave(chave_idempotencia)
        payload_hash = self._hash({"tipo": "RECEBER", "cliente_id": int(cliente_id), "valor_centavos": total,
                                   "vencimento": data_vencimento_base, "parcelas": n, "venda_id": venda_id,
                                   "usuario_id": usuario_id})
        if chave and usuario_id is None:
            raise FinanceiroError("O usuário autenticado é obrigatório para criação idempotente.")
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        titulos = []
        with self.db.atomic_tx() as conn:
            if chave:
                anterior = conn.execute("SELECT tipo_conta,payload_hash,resultado_json FROM financeiro_criacoes WHERE chave_idempotencia=?", (chave,)).fetchone()
                if anterior:
                    if anterior["tipo_conta"] != "RECEBER" or anterior["payload_hash"] != payload_hash:
                        raise FinanceiroError("A chave idempotente já foi usada com dados diferentes.")
                    return json.loads(anterior["resultado_json"])
            cliente = conn.execute("SELECT id FROM clientes WHERE id=?", (int(cliente_id),)).fetchone()
            if not cliente:
                raise FinanceiroError(f"Cliente #{cliente_id} não encontrado.")
            if venda_id is not None:
                venda = conn.execute("SELECT status,total_liquido,cliente_id FROM vendas WHERE id=?", (int(venda_id),)).fetchone()
                if not venda or venda["status"] != "FINALIZADA":
                    raise FinanceiroError("A conta a receber exige uma venda FINALIZADA existente.")
                if venda["cliente_id"] is None or int(venda["cliente_id"]) != int(cliente_id):
                    raise FinanceiroError("O cliente informado não está vinculado à venda de origem.")
                titulos_existentes = conn.execute(
                    "SELECT COALESCE(SUM(ROUND(valor_original*100)),0) FROM contas_receber WHERE venda_id=?",
                    (int(venda_id),),
                ).fetchone()[0]
                if int(titulos_existentes or 0) + total > self._valor_monetario_em_centavos(venda["total_liquido"], "Total da venda"):
                    raise FinanceiroError("As contas a receber excederiam o total líquido da venda.")
            for idx in range(1, n + 1):
                cents = base + (1 if idx <= resto else 0)
                row = conn.execute("""INSERT INTO contas_receber(cliente_id,venda_id,numero_parcela,total_parcelas,valor_original,valor_recebido,data_vencimento,status,criado_em)
                    VALUES(?,?,?,?,?,0,date(?,?),'ABERTA',?) RETURNING id,cliente_id,venda_id,numero_parcela,total_parcelas,valor_original,data_vencimento,status""",
                    (int(cliente_id), venda_id, idx, n, cents / 100, data_vencimento_base, f"+{(idx-1)*30} days", agora)).fetchone()
                titulos.append(dict(row))
            conn.execute("UPDATE clientes SET saldo_devedor=ROUND(saldo_devedor+?,2) WHERE id=?", (total / 100, int(cliente_id)))
            if usuario_id is not None:
                conn.execute(
                    """INSERT INTO logs_auditoria(usuario_id,acao,entidade,registro_id,detalhes,criado_em)
                       VALUES (?,'CRIAR_CONTAS_A_RECEBER','contas_receber',?,?,?)""",
                    (int(usuario_id), ",".join(str(t["id"]) for t in titulos),
                     f"Cliente #{int(cliente_id)}; total em centavos: {total}; parcelas: {n}; venda: {venda_id or 'manual'}", agora),
                )
            if chave:
                conn.execute(
                    "INSERT INTO financeiro_criacoes(tipo_conta,chave_idempotencia,payload_hash,usuario_id,resultado_json,criado_em) VALUES('RECEBER',?,?,?,?,?)",
                    (chave, payload_hash, int(usuario_id), json.dumps(titulos, sort_keys=True), agora),
                )
        return titulos

    def receber_conta(self, conta_receber_id: int, valor_recebido: float, usuario_id: int | None = None,
                      chave_idempotencia: str | None = None) -> dict[str, Any]:
        cents = self._valor_monetario_em_centavos(valor_recebido, "O valor recebido")
        if cents <= 0:
            raise FinanceiroError("O valor recebido deve ser maior que zero.")
        chave = self._chave(chave_idempotencia)
        payload = {"conta_receber_id": int(conta_receber_id), "valor_centavos": cents, "usuario_id": usuario_id}
        digest = self._hash(payload)
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.db.atomic_tx() as conn:
            if chave:
                old = conn.execute("SELECT payload_hash,resultado_json FROM financeiro_movimentos_ar WHERE chave_idempotencia=?", (chave,)).fetchone()
                if old:
                    if old["payload_hash"] != digest:
                        raise FinanceiroError("A chave idempotente já foi usada com conteúdo diferente.")
                    return json.loads(old["resultado_json"])
            conta = conn.execute("SELECT * FROM contas_receber WHERE id=?", (int(conta_receber_id),)).fetchone()
            if not conta:
                raise FinanceiroError(f"Conta a receber #{conta_receber_id} não encontrada.")
            original = self._valor_monetario_em_centavos(conta["valor_original"], "Valor original")
            acumulado = self._valor_monetario_em_centavos(conta["valor_recebido"], "Valor recebido acumulado")
            if cents > original - acumulado:
                raise FinanceiroError("Valor maior que o saldo da parcela.")
            novo = acumulado + cents
            status = "PAGA" if novo == original else "PARCIAL"
            resultado = {"conta_receber_id": int(conta_receber_id), "valor_recebido_acumulado": novo / 100,
                         "saldo_restante": (original - novo) / 100, "status": status}
            conn.execute("UPDATE contas_receber SET valor_recebido=?,status=?,data_recebimento=CASE WHEN ?='PAGA' THEN ? ELSE data_recebimento END WHERE id=?",
                         (novo / 100, status, status, agora, int(conta_receber_id)))
            if conta["cliente_id"]:
                conn.execute("UPDATE clientes SET saldo_devedor=MAX(0.0,ROUND(saldo_devedor-?,2)) WHERE id=?", (cents / 100, int(conta["cliente_id"])))
            conn.execute("INSERT INTO financeiro_movimentos_ar(conta_receber_id,valor_centavos,usuario_id,criado_em,chave_idempotencia,payload_hash,resultado_json) VALUES (?,?,?,?,?,?,?)",
                         (int(conta_receber_id), cents, usuario_id, agora, chave, digest, json.dumps(resultado, sort_keys=True)))
            return resultado

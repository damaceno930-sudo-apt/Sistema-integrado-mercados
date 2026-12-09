"""Fornecedores, compras e recebimentos atômicos com contas a pagar idempotentes."""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from database.db_manager import DatabaseManager


class ComprasError(Exception):
    """Erro de regra de negócio em compras e recebimentos."""


class ComprasService:
    MAX_ITENS = 500
    MAX_PARCELAS = 120

    def __init__(self, db: DatabaseManager):
        self.db = db

    @staticmethod
    def _agora() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _decimal(valor: Any, campo: str, minimo: Decimal = Decimal("0")) -> Decimal:
        try:
            numero = Decimal(str(valor))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ComprasError(f"{campo} deve ser numérico.") from exc
        if not numero.is_finite() or numero < minimo:
            raise ComprasError(f"{campo} deve ser finito e não negativo.")
        return numero

    @staticmethod
    def _cnpj_normalizado(cnpj: Any) -> str | None:
        if cnpj is None or not str(cnpj).strip():
            return None
        # Normaliza tanto inscrições numéricas quanto identificadores alfanuméricos:
        # o sistema guarda o valor, sem assumir um algoritmo externo de validação.
        valor = re.sub(r"[^A-Za-z0-9]", "", str(cnpj)).upper()
        if len(valor) != 14:
            raise ComprasError("CNPJ deve conter 14 caracteres após remover a pontuação.")
        return valor

    def cadastrar_fornecedor(self, dados: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(dados, dict):
            raise ComprasError("Dados do fornecedor inválidos.")
        nome = str(dados.get("nome") or "").strip()
        if not nome or len(nome) > 200:
            raise ComprasError("Informe o nome do fornecedor (até 200 caracteres).")
        cnpj = self._cnpj_normalizado(dados.get("cnpj"))
        telefone = str(dados.get("telefone") or "").strip()[:40] or None
        email = str(dados.get("email") or "").strip()[:254] or None
        agora = self._agora()
        with self.db.atomic_tx() as conn:
            if cnpj and conn.execute("SELECT id FROM fornecedores WHERE cnpj=?", (cnpj,)).fetchone():
                raise ComprasError("Já existe fornecedor cadastrado com este CNPJ.")
            cursor = conn.execute(
                """INSERT INTO fornecedores(nome,cnpj,telefone,email,criado_em,atualizado_em)
                   VALUES (?,?,?,?,?,?)""",
                (nome, cnpj, telefone, email, agora, agora),
            )
            return {"fornecedor_id": int(cursor.lastrowid), "nome": nome, "cnpj": cnpj, "ativo": True}

    @staticmethod
    def _limite_consulta(valor: Any, padrao: int = 100) -> int:
        try:
            return max(1, min(int(valor), 200))
        except (TypeError, ValueError):
            return padrao

    def listar_fornecedores(self, termo: str = "", limite: Any = 100) -> list[dict[str, Any]]:
        busca = str(termo or "").strip()[:100]
        like = f"%{busca}%"
        with self.db.connect() as conn:
            rows = conn.execute(
                """SELECT id AS fornecedor_id,nome,cnpj,telefone,email,ativo
                   FROM fornecedores WHERE (?='' OR nome LIKE ? COLLATE NOCASE OR cnpj LIKE ?)
                   ORDER BY nome COLLATE NOCASE,id LIMIT ?""",
                (busca, like, like, self._limite_consulta(limite)),
            ).fetchall()
            return [dict(row) for row in rows]

    def listar_compras(self, status: str = "", limite: Any = 100) -> list[dict[str, Any]]:
        status_filtro = str(status or "").strip().upper()
        permitidos = {"ABERTA", "RECEBIDA_PARCIAL", "RECEBIDA", "CANCELADA"}
        if status_filtro and status_filtro not in permitidos:
            raise ComprasError("Filtro de status de compra inválido.")
        with self.db.connect() as conn:
            rows = conn.execute(
                """SELECT c.id AS compra_id,c.fornecedor_id,f.nome AS fornecedor,c.documento_ref,c.status,
                          c.observacoes,c.criado_por,c.criado_em,c.atualizado_em,
                          COUNT(DISTINCT ci.id) AS total_itens,COALESCE(SUM(ci.quantidade_pedida*ci.custo_unitario),0) AS valor_estimado
                   FROM compras c JOIN fornecedores f ON f.id=c.fornecedor_id
                   LEFT JOIN compras_itens ci ON ci.compra_id=c.id
                   WHERE (?='' OR c.status=?) GROUP BY c.id ORDER BY c.id DESC LIMIT ?""",
                (status_filtro, status_filtro, self._limite_consulta(limite)),
            ).fetchall()
            return [dict(row) for row in rows]

    def obter_compra(self, compra_id: int) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            compra = conn.execute(
                """SELECT c.id AS compra_id,c.fornecedor_id,f.nome AS fornecedor,c.documento_ref,c.status,
                          c.observacoes,c.criado_por,c.criado_em,c.atualizado_em
                   FROM compras c JOIN fornecedores f ON f.id=c.fornecedor_id WHERE c.id=?""",
                (int(compra_id),),
            ).fetchone()
            if not compra:
                return None
            resultado = dict(compra)
            resultado["itens"] = [dict(row) for row in conn.execute(
                """SELECT ci.id AS compra_item_id,ci.produto_id,p.codigo_interno AS sku,p.descricao,
                          ci.quantidade_pedida,ci.quantidade_recebida,ci.custo_unitario
                   FROM compras_itens ci JOIN produtos p ON p.id=ci.produto_id
                   WHERE ci.compra_id=? ORDER BY ci.id""", (int(compra_id),),
            ).fetchall()]
            resultado["recebimentos"] = [dict(row) for row in conn.execute(
                """SELECT id AS recebimento_id,status,total,data_vencimento_base,total_parcelas,
                          observacoes,recebido_por,recebido_em
                   FROM compras_recebimentos WHERE compra_id=? ORDER BY id""", (int(compra_id),),
            ).fetchall()]
            return resultado

    def criar_compra(self, usuario_id: int, dados: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(dados, dict):
            raise ComprasError("Dados da compra inválidos.")
        try:
            fornecedor_id = int(dados.get("fornecedor_id"))
        except (TypeError, ValueError) as exc:
            raise ComprasError("Informe um fornecedor válido.") from exc
        itens = dados.get("itens")
        if not isinstance(itens, list) or not 1 <= len(itens) <= self.MAX_ITENS:
            raise ComprasError(f"Informe de 1 a {self.MAX_ITENS} itens para a compra.")
        consolidados: dict[int, tuple[Decimal, Decimal]] = {}
        for item in itens:
            if not isinstance(item, dict):
                raise ComprasError("Item da compra inválido.")
            try:
                produto_id = int(item.get("produto_id"))
            except (TypeError, ValueError) as exc:
                raise ComprasError("Produto da compra inválido.") from exc
            quantidade = self._decimal(item.get("quantidade"), "Quantidade", Decimal("0.0001"))
            custo = self._decimal(item.get("custo_unitario"), "Custo unitário")
            if quantidade > Decimal("999999") or custo > Decimal("999999999"):
                raise ComprasError("Quantidade ou custo fora do intervalo permitido.")
            antiga = consolidados.get(produto_id)
            if antiga and antiga[1] != custo:
                raise ComprasError("Linhas repetidas do mesmo produto devem usar o mesmo custo unitário.")
            consolidados[produto_id] = ((antiga[0] if antiga else Decimal(0)) + quantidade, custo)
        agora = self._agora()
        doc = str(dados.get("documento_ref") or "").strip()[:100] or None
        observacoes = str(dados.get("observacoes") or "").strip()[:1000] or None
        with self.db.atomic_tx() as conn:
            fornecedor = conn.execute("SELECT id,nome FROM fornecedores WHERE id=? AND ativo=1", (fornecedor_id,)).fetchone()
            if not fornecedor:
                raise ComprasError("Fornecedor não encontrado ou inativo.")
            for produto_id in consolidados:
                if not conn.execute("SELECT id FROM produtos WHERE id=? AND ativo=1", (produto_id,)).fetchone():
                    raise ComprasError(f"Produto #{produto_id} não encontrado ou inativo.")
            cursor = conn.execute(
                "INSERT INTO compras(fornecedor_id,documento_ref,status,observacoes,criado_por,criado_em,atualizado_em) VALUES (?,?, 'ABERTA',?,?,?,?)",
                (fornecedor_id, doc, observacoes, int(usuario_id), agora, agora),
            )
            compra_id = int(cursor.lastrowid)
            for produto_id, (quantidade, custo) in consolidados.items():
                conn.execute(
                    "INSERT INTO compras_itens(compra_id,produto_id,quantidade_pedida,custo_unitario) VALUES (?,?,?,?)",
                    (compra_id, produto_id, float(quantidade), float(custo)),
                )
        return {"compra_id": compra_id, "fornecedor_id": fornecedor_id, "status": "ABERTA",
                "itens": len(consolidados), "criado_em": agora}

    @staticmethod
    def _validar_data(data_texto: Any, rotulo: str, permitir_passada: bool = True) -> str:
        texto = str(data_texto or "").strip()
        try:
            parsed = date.fromisoformat(texto)
        except (TypeError, ValueError) as exc:
            raise ComprasError(f"{rotulo} inválida. Use YYYY-MM-DD.") from exc
        if parsed.isoformat() != texto:
            raise ComprasError(f"{rotulo} inválida. Use YYYY-MM-DD.")
        if not permitir_passada and parsed < date.today():
            raise ComprasError("Não é permitido receber um lote já vencido.")
        return texto

    def receber_compra(self, compra_id: int, usuario_id: int, dados: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(dados, dict) or dados.get("aceito") is not True:
            raise ComprasError("Somente o recebimento físico marcado como aceito pode atualizar estoque e gerar conta a pagar.")
        chave = str(dados.get("chave_idempotencia") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", chave):
            raise ComprasError("Informe chave_idempotencia estável (16 a 128 caracteres).")
        itens = dados.get("itens")
        if not isinstance(itens, list) or not 1 <= len(itens) <= self.MAX_ITENS:
            raise ComprasError(f"Informe de 1 a {self.MAX_ITENS} itens recebidos.")
        try:
            parcelas = int(dados.get("total_parcelas", 1))
        except (TypeError, ValueError) as exc:
            raise ComprasError("Quantidade de parcelas inválida.") from exc
        if not 1 <= parcelas <= self.MAX_PARCELAS:
            raise ComprasError(f"O número de parcelas deve ficar entre 1 e {self.MAX_PARCELAS}.")
        vencimento = self._validar_data(dados.get("data_vencimento_base"), "Data de vencimento")
        observacoes = str(dados.get("observacoes") or "").strip()[:1000] or None
        linhas = []
        for item in itens:
            if not isinstance(item, dict):
                raise ComprasError("Item recebido inválido.")
            try:
                compra_item_id = int(item.get("compra_item_id"))
            except (TypeError, ValueError) as exc:
                raise ComprasError("Informe compra_item_id válido.") from exc
            quantidade = self._decimal(item.get("quantidade"), "Quantidade recebida", Decimal("0.0001"))
            custo_in = item.get("custo_unitario")
            custo = None if custo_in is None else self._decimal(custo_in, "Custo unitário")
            lote = str(item.get("lote_codigo") or "").strip()[:100] or None
            validade = item.get("data_validade")
            validade = self._validar_data(validade, "Data de validade", permitir_passada=False) if validade else None
            linhas.append((compra_item_id, quantidade, custo, lote, validade))
        if len({row[0] for row in linhas}) != len(linhas):
            raise ComprasError("Cada item da compra pode aparecer uma única vez neste recebimento.")
        payload_canonico = {
            "compra_id": int(compra_id),
            "aceito": True,
            "itens": [
                {"compra_item_id": item_id, "quantidade": str(quantidade),
                 "custo_unitario": None if custo is None else str(custo),
                 "lote_codigo": lote, "data_validade": validade}
                for item_id, quantidade, custo, lote, validade in sorted(linhas, key=lambda row: row[0])
            ],
            "total_parcelas": parcelas,
            "data_vencimento_base": vencimento,
            "observacoes": observacoes,
        }
        payload_hash = hashlib.sha256(
            json.dumps(payload_canonico, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

        agora = self._agora()
        with self.db.atomic_tx() as conn:
            existente = conn.execute(
                "SELECT id,compra_id,status,total,payload_hash FROM compras_recebimentos WHERE chave_idempotencia=?", (chave,)
            ).fetchone()
            if existente:
                if int(existente["compra_id"]) != int(compra_id):
                    raise ComprasError("A chave idempotente já foi usada em outra compra.")
                if existente["payload_hash"] and existente["payload_hash"] != payload_hash:
                    raise ComprasError("A chave idempotente já foi usada com conteúdo diferente; confira o recebimento existente.")
                contas = [dict(r) for r in conn.execute(
                    "SELECT id,numero_parcela,total_parcelas,valor_original,data_vencimento,status FROM contas_pagar WHERE recebimento_id=? ORDER BY numero_parcela",
                    (int(existente["id"]),),
                )]
                return {"recebimento_id": int(existente["id"]), "status": existente["status"],
                        "total": float(existente["total"]), "duplicado": True, "contas_pagar": contas}

            compra = conn.execute(
                """SELECT c.id,c.fornecedor_id,c.documento_ref,c.status,f.nome AS fornecedor_nome
                   FROM compras c JOIN fornecedores f ON f.id=c.fornecedor_id WHERE c.id=?""",
                (int(compra_id),),
            ).fetchone()
            if not compra or compra["status"] in {"CANCELADA", "RECEBIDA"}:
                raise ComprasError("Compra não encontrada, cancelada ou já totalmente recebida.")

            linhas_validadas = []
            total_cent = 0
            for compra_item_id, quantidade, custo_in, lote, validade in linhas:
                item_compra = conn.execute(
                    """SELECT ci.id,ci.produto_id,ci.quantidade_pedida,ci.quantidade_recebida,ci.custo_unitario,
                              p.descricao,p.estoque_atual,p.preco_custo,p.controla_lote_validade,p.permite_fracionado
                       FROM compras_itens ci JOIN produtos p ON p.id=ci.produto_id
                       WHERE ci.id=? AND ci.compra_id=?""",
                    (compra_item_id, int(compra_id)),
                ).fetchone()
                if not item_compra:
                    raise ComprasError("Um item recebido não pertence a esta compra.")
                qtd = float(quantidade)
                if not bool(item_compra["permite_fracionado"]) and abs(qtd - round(qtd)) > 1e-9:
                    raise ComprasError(f"{item_compra['descricao']} não permite quantidade fracionada.")
                restante = float(item_compra["quantidade_pedida"]) - float(item_compra["quantidade_recebida"])
                if qtd > restante + 1e-9:
                    raise ComprasError(f"Quantidade recebida de {item_compra['descricao']} supera o saldo do pedido.")
                custo = Decimal(str(item_compra["custo_unitario"])) if custo_in is None else custo_in
                if bool(item_compra["controla_lote_validade"]) and (not lote or not validade):
                    raise ComprasError(f"{item_compra['descricao']} exige lote e validade porque o controle está habilitado.")
                if lote is None:
                    lote = "SEM-LOTE"
                custo_cent = int((custo * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                linha_cent = int((quantidade * custo * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                total_cent += linha_cent
                linhas_validadas.append((item_compra, qtd, custo, lote, validade, custo_cent))
            if total_cent <= 0:
                raise ComprasError("O total do recebimento aceito deve ser maior que zero.")

            cursor = conn.execute(
                """INSERT INTO compras_recebimentos
                   (compra_id,chave_idempotencia,status,total,data_vencimento_base,total_parcelas,observacoes,recebido_por,recebido_em,payload_hash)
                   VALUES (?,?,'ACEITO',?,?,?,?,?,?,?)""",
                (int(compra_id), chave, total_cent / 100, vencimento, parcelas, observacoes, int(usuario_id), agora, payload_hash),
            )
            recebimento_id = int(cursor.lastrowid)

            for item_compra, qtd, custo, lote, validade, custo_cent in linhas_validadas:
                produto_id = int(item_compra["produto_id"])
                estoque_anterior = Decimal(str(item_compra["estoque_atual"]))
                custo_anterior = Decimal(str(item_compra["preco_custo"]))
                quantidade_total = estoque_anterior + Decimal(str(qtd))
                custo_medio = custo if estoque_anterior <= 0 else (
                    estoque_anterior * custo_anterior + Decimal(str(qtd)) * custo
                ) / quantidade_total
                custo_medio = custo_medio.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                atualizado = conn.execute(
                    """UPDATE produtos SET estoque_atual=ROUND(estoque_atual+?,4), preco_custo=?, atualizado_em=?
                       WHERE id=? AND ativo=1""",
                    (qtd, float(custo_medio), agora, produto_id),
                )
                if atualizado.rowcount != 1:
                    raise ComprasError("Falha ao atualizar o estoque do produto recebido.")
                lotec = conn.execute(
                    """INSERT INTO estoque_lotes
                       (produto_id,compra_recebimento_id,lote_codigo,data_validade,custo_unitario,quantidade_recebida,quantidade_disponivel,origem,criado_em)
                       VALUES (?,?,?,?,?,?,?,'RECEBIMENTO',?)""",
                    (produto_id, recebimento_id, lote, validade, float(custo), qtd, qtd, agora),
                )
                lote_id = int(lotec.lastrowid)
                saldo = float(conn.execute("SELECT estoque_atual FROM produtos WHERE id=?", (produto_id,)).fetchone()[0])
                conn.execute(
                    """INSERT INTO estoque_kardex
                       (produto_id,tipo_movimento,quantidade,custo_unitario,saldo_apos,referencia_tipo,referencia_id,observacao,criado_em,lote_id)
                       VALUES (?,'ENTRADA_COMPRA',?,?,?,?,?,?,?,?)""",
                    (produto_id, qtd, float(custo), saldo, "COMPRA_RECEBIMENTO", recebimento_id,
                     f"Recebimento #{recebimento_id}, lote {lote}", agora, lote_id),
                )
                conn.execute(
                    "UPDATE compras_itens SET quantidade_recebida=ROUND(quantidade_recebida+?,4) WHERE id=?",
                    (qtd, int(item_compra["id"])),
                )
            pendentes = conn.execute(
                "SELECT COUNT(*) FROM compras_itens WHERE compra_id=? AND quantidade_recebida+0.000000001<quantidade_pedida",
                (int(compra_id),),
            ).fetchone()[0]
            novo_status = "RECEBIDA_PARCIAL" if pendentes else "RECEBIDA"
            conn.execute("UPDATE compras SET status=?,atualizado_em=? WHERE id=?", (novo_status, agora, int(compra_id)))

            parcela_cent = total_cent // parcelas
            resto_cent = total_cent - parcela_cent * parcelas
            titulos = []
            for numero in range(1, parcelas + 1):
                cent = parcela_cent + (resto_cent if numero == parcelas else 0)
                vencimento_dias = (numero - 1) * 30
                titulo = conn.execute(
                    """INSERT INTO contas_pagar
                       (fornecedor_nome,documento_ref,categoria,numero_parcela,total_parcelas,valor_original,valor_pago,
                        data_vencimento,status,criado_em,fornecedor_id,recebimento_id)
                       VALUES (?,?, 'MERCADORIA',?,?,?,0.0,date(?,?), 'ABERTA',?,?,?)
                       RETURNING id,numero_parcela,total_parcelas,valor_original,data_vencimento,status""",
                    (compra["fornecedor_nome"], compra["documento_ref"], numero, parcelas, cent / 100,
                     vencimento, f"+{vencimento_dias} days", agora, int(compra["fornecedor_id"]), recebimento_id),
                ).fetchone()
                titulos.append(dict(titulo))
            return {"recebimento_id": recebimento_id, "compra_id": int(compra_id), "status": "ACEITO",
                    "status_compra": novo_status, "total": total_cent / 100, "duplicado": False,
                    "contas_pagar": titulos}

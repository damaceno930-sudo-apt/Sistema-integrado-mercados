import math
import sqlite3
from datetime import datetime
from typing import Any
from database.db_manager import DatabaseManager


class CadastrosError(Exception):
    """Erro de regra de negócio no módulo de cadastros."""


class CadastrosService:
    """Serviço de cadastro de produtos, listas de preço, vendedores e usuários."""

    def __init__(self, db: DatabaseManager):
        self.db = db

    _CAMPOS_CONSULTA = (
        "id, codigo_interno, ean_gtin, descricao, unidade, preco_venda, estoque_atual, "
        "permite_fracionado, controla_lote_validade"
    )

    @classmethod
    def _produto_para_consulta(cls, r) -> dict[str, Any]:
        return {
            "id": int(r["id"]),
            "codigo_interno": r["codigo_interno"],
            "sku": r["codigo_interno"],
            "ean_gtin": r["ean_gtin"],
            "descricao": r["descricao"],
            "unidade": r["unidade"],
            "preco_venda": round(float(r["preco_venda"]), 2),
            "estoque_atual": round(float(r["estoque_atual"]), 3),
            "permite_fracionado": bool(r["permite_fracionado"]),
            "controla_lote_validade": bool(r["controla_lote_validade"]),
        }

    def consultar_produto(self, codigo: str, balanca: bool = False) -> dict[str, Any] | None:
        """Busca por SKU/código interno, EAN/GTIN ou identificador adicional (inclui QR exato)."""
        cod = (codigo or "").strip()
        if not cod or len(cod) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in cod):
            return None
        with self.db.connect() as conn:
            if balanca:
                sem_zeros = cod.lstrip("0") or "0"
                row = conn.execute(
                    f"SELECT {self._CAMPOS_CONSULTA} FROM produtos WHERE ativo=1 "
                    "AND (ltrim(codigo_interno,'0')=? OR codigo_interno=?) LIMIT 1",
                    (sem_zeros, cod),
                ).fetchone()
            else:
                row = conn.execute(
                    f"SELECT {self._CAMPOS_CONSULTA} FROM produtos WHERE ativo=1 AND "
                    "(ean_gtin=? OR codigo_interno=? OR id IN "
                    "(SELECT produto_id FROM produto_identificadores WHERE codigo=?)) LIMIT 1",
                    (cod, cod, cod),
                ).fetchone()
        return self._produto_para_consulta(row) if row else None

    def buscar_produtos(self, termo: str, limite: int = 10) -> list[dict[str, Any]]:
        """Busca por parte do nome (mínimo 2 letras), só produtos ativos."""
        t = (termo or "").strip()
        if len(t) < 2:
            raise CadastrosError("Digite pelo menos 2 letras para buscar pelo nome.")
        escapado = t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT {self._CAMPOS_CONSULTA} FROM produtos WHERE ativo=1 "
                "AND descricao LIKE ? ESCAPE '\\' ORDER BY descricao LIMIT ?",
                (f"%{escapado}%", max(1, min(int(limite), 25))),
            ).fetchall()
        return [self._produto_para_consulta(r) for r in rows]

    @staticmethod
    def _validar_identificador(codigo: Any, tipo: Any) -> tuple[str, str]:
        valor = str(codigo or "").strip()
        classe = str(tipo or "OUTRO").strip().upper()
        if not valor or len(valor) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in valor):
            raise CadastrosError("Código adicional deve ter 1 a 128 caracteres imprimíveis.")
        if classe not in {"EAN_GTIN", "SKU", "QR", "OUTRO"}:
            raise CadastrosError("Tipo de identificador inválido.")
        return valor, classe

    @staticmethod
    def _validar_codigo_livre(conn, codigo: str) -> None:
        if conn.execute(
            "SELECT 1 FROM produtos WHERE codigo_interno=? OR ean_gtin=? UNION ALL "
            "SELECT 1 FROM produto_identificadores WHERE codigo=? LIMIT 1",
            (codigo, codigo, codigo),
        ).fetchone():
            raise CadastrosError(f"O identificador '{codigo}' já pertence a outro código de produto.")

    def cadastrar_produto(self, dados: dict[str, Any]) -> dict[str, Any]:
        codigo_interno = (dados.get("codigo_interno") or dados.get("sku") or "").strip()
        descricao = (dados.get("descricao") or "").strip()
        if not codigo_interno or not descricao:
            raise CadastrosError("SKU/código interno e descrição são obrigatórios.")
        ean_gtin = "".join(ch for ch in str(dados.get("ean_gtin") or "") if ch.isdigit()) or None
        unidade = (dados.get("unidade") or "UN").strip().upper()
        ncm = (dados.get("ncm") or "00000000").strip()
        cfop_padrao = (dados.get("cfop_padrao") or "5102").strip()
        controla_lote = dados.get("controla_lote_validade", False)
        if controla_lote not in (True, False, 0, 1):
            raise CadastrosError("controla_lote_validade deve ser booleano.")
        identificadores = dados.get("identificadores") or []
        if not isinstance(identificadores, list) or len(identificadores) > 20:
            raise CadastrosError("Informe até 20 códigos adicionais para o produto.")
        try:
            preco_custo = float(dados.get("preco_custo") or 0.0)
            preco_venda = float(dados.get("preco_venda") or 0.0)
            estoque_inicial = float(dados.get("estoque_inicial") or 0.0)
        except (TypeError, ValueError) as exc:
            raise CadastrosError("Preços e estoque inicial devem ser números.") from exc
        if not all(math.isfinite(v) for v in (preco_custo, preco_venda, estoque_inicial)):
            raise CadastrosError("Preços e estoque inicial devem ser números finitos.")
        preco_custo = round(max(0.0, preco_custo), 4)
        preco_venda = round(max(0.0, preco_venda), 2)
        estoque_inicial = round(max(0.0, estoque_inicial), 4)
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.db.atomic_tx() as conn:
            if conn.execute("SELECT 1 FROM produtos WHERE codigo_interno=?", (codigo_interno,)).fetchone():
                raise CadastrosError(f"Já existe um produto com o SKU/código interno '{codigo_interno}'.")
            if ean_gtin and conn.execute("SELECT 1 FROM produtos WHERE ean_gtin=?", (ean_gtin,)).fetchone():
                raise CadastrosError(f"Já existe um produto com o EAN/GTIN {ean_gtin}.")
            vistos = {codigo_interno}
            if ean_gtin:
                vistos.add(ean_gtin)
            identificadores_limpos = []
            for item in identificadores:
                if not isinstance(item, dict):
                    raise CadastrosError("Identificador adicional inválido.")
                codigo, tipo = self._validar_identificador(item.get("codigo"), item.get("tipo"))
                if codigo in vistos:
                    raise CadastrosError("Código adicional repetido no cadastro do produto.")
                self._validar_codigo_livre(conn, codigo)
                vistos.add(codigo)
                identificadores_limpos.append((codigo, tipo))
            try:
                cur = conn.execute(
                    """INSERT INTO produtos
                       (codigo_interno,ean_gtin,descricao,unidade,ncm,cfop_padrao,preco_custo,preco_venda,
                        estoque_atual,ativo,atualizado_em,controla_lote_validade)
                       VALUES (?,?,?,?,?,?,?,?,?,1,?,?)""",
                    (codigo_interno, ean_gtin, descricao, unidade, ncm, cfop_padrao, preco_custo,
                     preco_venda, estoque_inicial, agora, int(bool(controla_lote))),
                )
            except sqlite3.IntegrityError as exc:
                raise CadastrosError(f"Não foi possível cadastrar o produto: {exc}") from exc
            produto_id = int(cur.lastrowid)
            for codigo, tipo in identificadores_limpos:
                conn.execute("INSERT INTO produto_identificadores(produto_id,codigo,tipo) VALUES (?,?,?)",
                             (produto_id, codigo, tipo))
            lote_id = None
            if controla_lote and estoque_inicial > 0:
                lote_cur = conn.execute(
                    """INSERT INTO estoque_lotes
                       (produto_id,lote_codigo,data_validade,custo_unitario,quantidade_recebida,
                        quantidade_disponivel,origem,criado_em)
                       VALUES (?, ?, NULL, ?, ?, ?, 'SALDO_LEGADO', ?)""",
                    (produto_id, f"LEGADO-{produto_id}", preco_custo, estoque_inicial, estoque_inicial, agora),
                )
                lote_id = int(lote_cur.lastrowid)
            if estoque_inicial > 0:
                conn.execute(
                    """INSERT INTO estoque_kardex
                       (produto_id,tipo_movimento,quantidade,custo_unitario,saldo_apos,referencia_tipo,
                        referencia_id,observacao,criado_em,lote_id)
                       VALUES (?,'ENTRADA_INVENTARIO',?,?,?,'CADASTRO',?,?,?,?)""",
                    (produto_id, estoque_inicial, preco_custo, estoque_inicial, produto_id,
                     "Saldo inicial; validade não informada" if controla_lote else "Saldo inicial no cadastro",
                     agora, lote_id),
                )
        return {"id": produto_id, "codigo_interno": codigo_interno, "sku": codigo_interno,
                "descricao": descricao, "preco_venda": preco_venda,
                "controla_lote_validade": bool(controla_lote)}

    def definir_controle_lote_validade(self, produto_id: int, habilitado: bool) -> dict[str, Any]:
        if habilitado not in (True, False, 0, 1):
            raise CadastrosError("Informe um estado booleano válido.")
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.db.atomic_tx() as conn:
            produto = conn.execute("SELECT id,estoque_atual FROM produtos WHERE id=?", (int(produto_id),)).fetchone()
            if not produto:
                raise CadastrosError("Produto não encontrado.")
            if bool(habilitado):
                rastreado = float(conn.execute(
                    "SELECT COALESCE(SUM(quantidade_disponivel),0) FROM estoque_lotes WHERE produto_id=?",
                    (int(produto_id),),
                ).fetchone()[0])
                saldo_sem_lote = round(float(produto["estoque_atual"]) - rastreado, 4)
                if saldo_sem_lote < -1e-6:
                    raise CadastrosError("O saldo por lotes excede o estoque agregado; regularize antes de ativar o controle.")
                if saldo_sem_lote > 1e-6:
                    conn.execute(
                        """INSERT INTO estoque_lotes
                           (produto_id,lote_codigo,data_validade,custo_unitario,quantidade_recebida,
                            quantidade_disponivel,origem,criado_em)
                           SELECT id,?,NULL,preco_custo,?,?, 'SALDO_LEGADO', ? FROM produtos WHERE id=?""",
                        (f"LEGADO-{int(produto_id)}", saldo_sem_lote, saldo_sem_lote, agora, int(produto_id)),
                    )
            conn.execute("UPDATE produtos SET controla_lote_validade=?,atualizado_em=? WHERE id=?",
                         (int(bool(habilitado)), agora, int(produto_id)))
        return {"produto_id": int(produto_id), "controla_lote_validade": bool(habilitado)}

    def adicionar_identificador(self, produto_id: int, codigo: str, tipo: str = "OUTRO") -> dict[str, Any]:
        codigo, tipo = self._validar_identificador(codigo, tipo)
        with self.db.atomic_tx() as conn:
            produto = conn.execute("SELECT id FROM produtos WHERE id=? AND ativo=1", (int(produto_id),)).fetchone()
            if not produto:
                raise CadastrosError("Produto não encontrado ou inativo.")
            self._validar_codigo_livre(conn, codigo)
            cur = conn.execute("INSERT INTO produto_identificadores(produto_id,codigo,tipo) VALUES (?,?,?)",
                               (int(produto_id), codigo, tipo))
            return {"identificador_id": int(cur.lastrowid), "produto_id": int(produto_id),
                    "codigo": codigo, "tipo": tipo}

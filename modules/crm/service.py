import math
from datetime import datetime
from typing import Any
from database.db_manager import DatabaseManager


class CrmError(Exception):
    """Erro de regra de negócio no módulo de clientes, crediário e CRM."""


class CrmService:
    """Serviço de gestão de clientes, limite de crediário e CRM."""

    TIPOS_INTERACAO = {"NOTA", "COBRANCA", "PROMOCAO", "RECLAMACAO", "FIDELIDADE"}

    def __init__(self, db: DatabaseManager):
        self.db = db

    def _validar_pin_gerente(self, conn, pin_gerente: str | None, acao: str, registro_id: str, detalhes: str = "") -> int:
        if not pin_gerente:
            raise CrmError("PIN do gerente é obrigatório para alterar limite ou bloquear/desbloquear crediário.")
        gerentes = conn.execute(
            "SELECT id, pin_gerente_hash, pin_gerente_salt FROM usuarios WHERE ativo = 1 AND UPPER(perfil) IN ('GERENTE', 'ADMIN') AND pin_gerente_hash IS NOT NULL"
        ).fetchall()
        for g in gerentes:
            if self.db.verify_secret(str(pin_gerente), g["pin_gerente_hash"], g["pin_gerente_salt"]):
                conn.execute(
                    "INSERT INTO logs_auditoria (usuario_id, autorizador_id, acao, entidade, registro_id, detalhes) VALUES (?, ?, ?, 'clientes', ?, ?)",
                    (g["id"], g["id"], acao, registro_id, detalhes.strip()),
                )
                return int(g["id"])
        raise CrmError("PIN de gerente inválido.")

    def cadastrar_cliente(self, dados: dict[str, Any]) -> dict[str, Any]:
        nome = (dados.get("nome") or "").strip()
        if not nome:
            raise CrmError("O nome do cliente é obrigatório.")
        # Correção auditoria: CPF/CNPJ só com dígitos (igual à importação CSV); antes "123.456.789-01" e
        # "12345678901" eram aceitos como clientes diferentes.
        cpf_cnpj = "".join(ch for ch in str(dados.get("cpf_cnpj") or "") if ch.isdigit()) or None
        telefone = (dados.get("telefone") or "").strip() or None
        email = (dados.get("email") or "").strip() or None
        endereco = (dados.get("endereco") or "").strip() or None
        lista_preco_id = dados.get("lista_preco_id")
        try:
            limite_bruto = float(dados.get("limite_credito") or 0.0)
        except (TypeError, ValueError) as exc:
            raise CrmError("O limite de crédito deve ser um número.") from exc
        if not math.isfinite(limite_bruto):
            raise CrmError("O limite de crédito deve ser um número finito.")
        limite_credito = round(max(0.0, limite_bruto), 2)
        data_nascimento = (dados.get("data_nascimento") or "").strip() or None
        observacoes_crm = (dados.get("observacoes_crm") or "").strip() or None
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.db.atomic_tx() as conn:
            if cpf_cnpj and conn.execute("SELECT id FROM clientes WHERE cpf_cnpj = ?", (cpf_cnpj,)).fetchone():
                raise CrmError(f"Já existe um cliente cadastrado com CPF/CNPJ {cpf_cnpj}.")
            if lista_preco_id and not conn.execute(
                "SELECT 1 FROM listas_preco WHERE id = ?", (int(lista_preco_id),)
            ).fetchone():
                raise CrmError(f"Lista de preço #{lista_preco_id} não encontrada.")
            cur = conn.execute(
                """
                INSERT INTO clientes (
                    nome, cpf_cnpj, telefone, email, endereco, lista_preco_id,
                    limite_credito, saldo_devedor, bloqueado_crediario,
                    data_nascimento, observacoes_crm, criado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0.0, 0, ?, ?, ?)
                """,
                (nome, cpf_cnpj, telefone, email, endereco, int(lista_preco_id) if lista_preco_id else None,
                 limite_credito, data_nascimento, observacoes_crm, agora),
            )
            cliente_id = int(cur.lastrowid)
        return self.obter_ficha_cliente(cliente_id)

    def obter_ficha_cliente(self, cliente_id: int) -> dict[str, Any]:
        with self.db.connect() as conn:
            cli = conn.execute("SELECT * FROM clientes WHERE id = ?", (int(cliente_id),)).fetchone()
            if not cli:
                raise CrmError(f"Cliente #{cliente_id} não encontrado.")
        limite = float(cli["limite_credito"])
        devedor = float(cli["saldo_devedor"])
        ficha = dict(cli)
        ficha["limite_disponivel"] = round(max(0.0, limite - devedor), 2)
        ficha["bloqueado_crediario"] = bool(cli["bloqueado_crediario"])
        return ficha

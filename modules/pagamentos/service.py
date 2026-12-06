from typing import Any
from database.db_manager import DatabaseManager


class PagamentosError(Exception):
    """Erro de regra de negócio na integração com adquirentes e pagamentos."""


class PagamentosNaoConfigurados(PagamentosError):
    """Nenhum provedor real foi integrado; não é permitido simular aprovação."""


class PagamentosService:
    FORMAS_ELETRONICAS = {"CREDITO", "DEBITO", "PIX", "VOUCHER"}

    def __init__(self, db: DatabaseManager, provedor_tef: Any | None = None):
        self.db = db
        self.provedor_tef = provedor_tef

    def autorizar_transacao(self, dados: dict[str, Any]) -> dict[str, Any]:
        # Este serviço não possui uma integração real e verificável com TEF/adquirente.
        # Não retornar sucesso, NSU fictício ou estado "APROVADA".
        raise PagamentosNaoConfigurados(
            "Pagamentos eletrônicos não estão habilitados. Use dinheiro até configurar um provedor real."
        )

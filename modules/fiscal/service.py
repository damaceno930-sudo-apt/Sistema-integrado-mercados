import random
from datetime import datetime
from typing import Any
from database.db_manager import DatabaseManager


class FiscalError(Exception):
    """Erro de regra de negócio no módulo fiscal e emissão de comprovantes."""


def calcular_dv_modulo11(chave_43: str) -> str:
    if len(chave_43) != 43 or not chave_43.isdigit():
        raise FiscalError("A base da chave de acesso deve conter 43 dígitos numéricos.")
    peso = 2
    soma = 0
    for digito in reversed(chave_43):
        soma += int(digito) * peso
        peso = 2 if peso == 9 else peso + 1
    resto = soma % 11
    return "0" if resto in (0, 1) else str(11 - resto)


def gerar_chave_acesso(cuf: str, aamm: str, cnpj: str, modelo: str, serie: str, numero: int, tp_emis: str, cnf: str | None = None) -> str:
    cnpj_num = "".join(ch for ch in cnpj if ch.isdigit()).zfill(14)
    cod_num = (cnf or f"{random.randint(1, 99999999):08d}").zfill(8)
    base_43 = f"{str(cuf).zfill(2)}{str(aamm).zfill(4)}{cnpj_num}{str(modelo).zfill(2)}{str(serie).zfill(3)}{int(numero):09d}{str(tp_emis).zfill(1)}{cod_num}"
    return base_43 + calcular_dv_modulo11(base_43)


class FiscalService:
    def __init__(self, db: DatabaseManager, emitente_config: dict[str, Any] | None = None):
        self.db = db
        self.emitente = emitente_config or {
            "razao_social": "SISTEMA INTEGRADO MERCADOS LTDA",
            "nome_fantasia": "SISTEMA INTEGRADO MERCADOS",
            "cnpj": "00000000000191",
            "cuf": "28",
            "endereco": "LOJA PRINCIPAL - REDE LOCAL",
            "ambiente": "2",
        }

    def gerar_cupom_nao_fiscal_conferencia(self, venda_id: int, largura_colunas: int = 48) -> dict[str, Any]:
        with self.db.connect() as conn:
            venda = conn.execute("SELECT * FROM vendas WHERE id = ?", (int(venda_id),)).fetchone()
            if not venda:
                raise FiscalError(f"Venda #{venda_id} não encontrada.")
            itens = conn.execute(
                """
                SELECT vi.*, p.descricao, p.unidade
                FROM venda_itens vi JOIN produtos p ON p.id = vi.produto_id
                WHERE vi.venda_id = ? AND vi.cancelado = 0
                """,
                (int(venda_id),),
            ).fetchall()
        sep = "-" * largura_colunas
        linhas = [
            self.emitente["nome_fantasia"].center(largura_colunas),
            "COMPROVANTE NAO FISCAL - CONFERENCIA".center(largura_colunas),
            "*** SEM VALOR FISCAL ***".center(largura_colunas),
            sep,
            f"Venda #{int(venda_id):06d} | Total: R$ {float(venda['total_liquido']):.2f}",
            sep,
        ]
        for it in itens:
            linhas.append(f"{str(it['descricao'])[:24]:<24} {float(it['quantidade']):g} x {float(it['preco_unitario']):.2f}")
        return {
            "tipo": "NAO_FISCAL_CONFERENCIA",
            "venda_id": int(venda_id),
            "texto_termico": "\n".join(linhas),
            "gerado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

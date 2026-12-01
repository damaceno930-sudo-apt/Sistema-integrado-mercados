from flask import request


def corpo_json_objeto() -> dict:
    """Retorna o corpo da requisição como objeto JSON ou falha com ValueError."""
    bruto = request.get_data()
    if not bruto.strip():
        return {}
    dados = request.get_json(force=True, silent=True)
    if not isinstance(dados, dict):
        raise ValueError("O corpo da requisição deve ser um objeto JSON válido.")
    return dados

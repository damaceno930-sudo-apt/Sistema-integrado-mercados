import sqlite3

from flask import Blueprint, current_app, g, jsonify, request

from core.http import corpo_json_objeto
from modules.cadastros.service import CadastrosError
from modules.pdv.service import PdvError


def criar_blueprint(cad_svc, pdv_svc) -> Blueprint:
    """Cria as rotas HTTP do PDV sobre serviços já configurados pela aplicação."""
    bp = Blueprint("pdv_api", __name__)

    @bp.get("/api/produtos/consulta")
    def consulta_produto():
        """Consulta do PDV por código EAN/código interno ou trecho do nome."""
        busca = (request.args.get("busca") or "").strip()
        if busca:
            try:
                return jsonify({"produtos": cad_svc.buscar_produtos(busca)})
            except CadastrosError as exc:
                return jsonify({"erro": str(exc)}), 400

        produto = cad_svc.consultar_produto(
            request.args.get("codigo", ""),
            balanca=request.args.get("balanca") == "1",
        )
        if produto is None:
            return jsonify({"erro": "Produto não encontrado."}), 404
        return jsonify(produto)

    @bp.post("/api/pdv/finalizar")
    def finalizar_venda():
        try:
            dados = corpo_json_objeto()
            resultado = pdv_svc.finalizar_venda(g.usuario["id"], dados)
            return jsonify(resultado), 200 if resultado.get("duplicada") else 201
        except PdvError as exc:
            return jsonify({"erro": str(exc)}), 400
        except sqlite3.Error:
            current_app.logger.exception("Falha SQLite ao finalizar venda do PDV")
            return jsonify({"erro": "Falha interna ao registrar a venda."}), 500

    return bp

from flask import Blueprint, g, jsonify, request

from core.http import corpo_json_objeto
from modules.compras.service import ComprasError


def criar_blueprint(compras_svc) -> Blueprint:
    bp = Blueprint("compras_api", __name__)

    @bp.post("/api/fornecedores")
    def cadastrar_fornecedor():
        try:
            return jsonify(compras_svc.cadastrar_fornecedor(corpo_json_objeto())), 201
        except ComprasError as exc:
            return jsonify({"erro": str(exc)}), 400

    @bp.get("/api/fornecedores")
    def listar_fornecedores():
        return jsonify({"fornecedores": compras_svc.listar_fornecedores(
            request.args.get("q", ""), request.args.get("limite", 100)
        )})

    @bp.post("/api/compras")
    def criar_compra():
        try:
            return jsonify(compras_svc.criar_compra(g.usuario["id"], corpo_json_objeto())), 201
        except ComprasError as exc:
            return jsonify({"erro": str(exc)}), 400

    @bp.get("/api/compras")
    def listar_compras():
        try:
            return jsonify({"compras": compras_svc.listar_compras(
                request.args.get("status", ""), request.args.get("limite", 100)
            )})
        except ComprasError as exc:
            return jsonify({"erro": str(exc)}), 400

    @bp.get("/api/compras/<int:compra_id>")
    def obter_compra(compra_id: int):
        compra = compras_svc.obter_compra(compra_id)
        if not compra:
            return jsonify({"erro": "Compra não encontrada."}), 404
        return jsonify(compra)

    @bp.post("/api/compras/<int:compra_id>/recebimentos")
    def receber_compra(compra_id: int):
        try:
            return jsonify(compras_svc.receber_compra(compra_id, g.usuario["id"], corpo_json_objeto())), 201
        except ComprasError as exc:
            return jsonify({"erro": str(exc)}), 400

    return bp

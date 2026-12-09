"""Rotas HTTP para contagem de inventário. O ator é sempre obtido da sessão."""
from flask import Blueprint, g, jsonify, request

from modules.estoque.service import InventarioConflict, InventarioError


def criar_blueprint(inventario_svc):
    bp = Blueprint("estoque_contagens_api", __name__)

    @bp.post("/api/estoque/contagens")
    def abrir():
        try:
            dados = request.get_json(silent=True) or {}
            return jsonify(inventario_svc.abrir(g.usuario["id"], dados.get("observacao", ""))), 201
        except InventarioError as exc:
            return jsonify({"erro": str(exc)}), 400

    @bp.post("/api/estoque/contagens/<int:contagem_id>/itens")
    def registrar_item(contagem_id):
        try:
            dados = request.get_json(silent=True) or {}
            return jsonify(inventario_svc.registrar_item(contagem_id, g.usuario["id"], dados.get("produto_id"), dados.get("quantidade_contada"))), 201
        except InventarioConflict as exc:
            return jsonify({"erro": str(exc)}), 409
        except (InventarioError, TypeError, ValueError) as exc:
            return jsonify({"erro": str(exc)}), 400

    @bp.get("/api/estoque/contagens/<int:contagem_id>")
    def obter(contagem_id):
        try:
            return jsonify(inventario_svc.obter(contagem_id))
        except InventarioError as exc:
            return jsonify({"erro": str(exc)}), 404

    @bp.post("/api/estoque/contagens/<int:contagem_id>/aplicar")
    def aplicar(contagem_id):
        try:
            dados = request.get_json(silent=True) or {}
            resultado = inventario_svc.aplicar(contagem_id, g.usuario["id"], dados.get("pin_gerente"), dados.get("motivo"))
            return jsonify(resultado), 200
        except InventarioConflict as exc:
            return jsonify({"erro": str(exc)}), 409
        except InventarioError as exc:
            return jsonify({"erro": str(exc)}), 400

    return bp

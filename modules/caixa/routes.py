from flask import Blueprint, g, jsonify, render_template, request

from core.http import corpo_json_objeto
from modules.caixa.service import CaixaError


def criar_blueprint(caixa_svc, cfg_svc=None) -> Blueprint:
    bp = Blueprint("caixa_api", __name__)

    @bp.get("/api/caixa/sessoes/atual")
    def sessao_atual():
        terminal_id = request.args.get("terminal_id", "")
        try:
            return jsonify({"sessao": caixa_svc.sessao_atual(terminal_id, g.usuario["id"])})
        except CaixaError as exc:
            return jsonify({"erro": str(exc)}), 400

    @bp.post("/api/caixa/sessoes/abrir")
    def abrir_sessao():
        try:
            dados = corpo_json_objeto()
            return jsonify(caixa_svc.abrir(
                dados.get("terminal_id", ""), g.usuario["id"], dados.get("valor_abertura", 0)
            )), 201
        except CaixaError as exc:
            return jsonify({"erro": str(exc)}), 400

    @bp.get("/api/caixa/sessoes/<int:sessao_id>/relatorio")
    def relatorio_fechamento(sessao_id: int):
        try:
            return jsonify(caixa_svc.obter_relatorio_fechamento(
                sessao_id, g.usuario["id"], g.usuario.get("perfil", "OPERADOR")
            ))
        except CaixaError as exc:
            return jsonify({"erro": str(exc)}), 400

    @bp.get("/api/caixa/sessoes/<int:sessao_id>/relatorio/imprimir")
    def relatorio_fechamento_imprimir(sessao_id: int):
        try:
            relatorio = caixa_svc.obter_relatorio_fechamento(
                sessao_id, g.usuario["id"], g.usuario.get("perfil", "OPERADOR")
            )
            return render_template("relatorio_fechamento_imprimir.html", relatorio=relatorio)
        except CaixaError as exc:
            return jsonify({"erro": str(exc)}), 400

    @bp.post("/api/caixa/sessoes/<int:sessao_id>/fechar")
    def fechar_sessao(sessao_id: int):
        try:
            dados = corpo_json_objeto()
            return jsonify(caixa_svc.fechar(
                sessao_id, g.usuario["id"], dados.get("contagens"),
                dados.get("justificativa", ""), dados.get("pin_gerente", ""),
            ))
        except CaixaError as exc:
            return jsonify({"erro": str(exc)}), 400

    def _movimento(sessao_id: int, tipo: str):
        try:
            dados = corpo_json_objeto()
            return jsonify(caixa_svc.registrar_movimento(
                sessao_id, g.usuario["id"], tipo, dados.get("valor"), dados.get("motivo", "")
            )), 201
        except CaixaError as exc:
            return jsonify({"erro": str(exc)}), 400

    @bp.post("/api/caixa/sessoes/<int:sessao_id>/reforcos")
    def registrar_reforco(sessao_id: int):
        return _movimento(sessao_id, "REFORCO")

    @bp.post("/api/caixa/sessoes/<int:sessao_id>/sangrias")
    def registrar_sangria(sessao_id: int):
        return _movimento(sessao_id, "SANGRIA")

    return bp

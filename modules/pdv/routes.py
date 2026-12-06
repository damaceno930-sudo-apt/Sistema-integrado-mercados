import sqlite3

from flask import Blueprint, current_app, g, jsonify, request

from core.http import corpo_json_objeto
from modules.cadastros.service import CadastrosError
from modules.pdv.service import PdvConflict, PdvError
from modules.pdv.reconciliacao_service import ReconciliacaoError

MAX_CORPO_PDV_BYTES = 300_000


def criar_blueprint(cad_svc, pdv_svc, reconciliacao_svc=None) -> Blueprint:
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
        dados = None
        try:
            if request.content_length and request.content_length > MAX_CORPO_PDV_BYTES:
                return jsonify({"erro": "Payload da venda excede o limite permitido."}), 413
            dados = corpo_json_objeto()
            with pdv_svc.db.atomic_tx() as conn:
                resultado = pdv_svc.finalizar_venda(g.usuario["id"], dados, conn=conn)
                if reconciliacao_svc:
                    reconciliacao_svc.marcar_venda_registrada(
                        conn, g.usuario["id"], str(dados.get("uuid_local") or ""), int(resultado["venda_id"])
                    )
            return jsonify(resultado), 200 if resultado.get("duplicada") else 201
        except PdvConflict as exc:
            return jsonify({"erro": str(exc), "conflito_uuid": True}), 409
        except PdvError as exc:
            if reconciliacao_svc and isinstance(dados, dict):
                try:
                    reconciliacao_svc.registrar_recusa(g.usuario["id"], dados, 400, str(exc))
                except ReconciliacaoError as audit_exc:
                    # Payloads sem identidade estável não são conciliáveis; o motivo original continua sendo
                    # devolvido ao PDV. Falhas técnicas de persistência, porém, não podem virar recusa perdida.
                    if audit_exc.status_code >= 500:
                        current_app.logger.exception("Falha ao persistir recusa de venda do PDV")
                        return jsonify({"erro": "Falha ao registrar a recusa; mantenha a venda para tentar novamente."}), 500
                    current_app.logger.warning("Recusa do PDV sem registro central: %s", audit_exc)
                except sqlite3.Error:
                    current_app.logger.exception("Falha SQLite ao registrar recusa de venda do PDV")
                    return jsonify({"erro": "Falha ao registrar a recusa; mantenha a venda para tentar novamente."}), 500
            return jsonify({"erro": str(exc)}), 400
        except sqlite3.Error:
            current_app.logger.exception("Falha SQLite ao finalizar venda do PDV")
            return jsonify({"erro": "Falha interna ao registrar a venda."}), 500

    @bp.get("/api/pdv/recusas")
    def listar_recusas():
        try:
            return jsonify(reconciliacao_svc.listar(
                request.args.get("status", "ABERTA"),
                request.args.get("limite", 50, type=int) or 50,
                request.args.get("offset", 0, type=int) or 0,
            ))
        except ReconciliacaoError as exc:
            return jsonify({"erro": str(exc)}), exc.status_code

    @bp.get("/api/pdv/recusas/<int:recusa_id>")
    def obter_recusa(recusa_id: int):
        try:
            return jsonify(reconciliacao_svc.obter(recusa_id))
        except ReconciliacaoError as exc:
            return jsonify({"erro": str(exc)}), exc.status_code

    @bp.put("/api/pdv/recusas/<int:recusa_id>/correcao")
    def corrigir_recusa(recusa_id: int):
        try:
            if request.content_length and request.content_length > MAX_CORPO_PDV_BYTES:
                return jsonify({"erro": "Payload corrigido excede o limite permitido."}), 413
            dados = corpo_json_objeto()
            return jsonify(reconciliacao_svc.corrigir(
                recusa_id, g.usuario["id"], dados.get("payload"), dados.get("justificativa")
            ))
        except ReconciliacaoError as exc:
            return jsonify({"erro": str(exc)}), exc.status_code

    @bp.post("/api/pdv/recusas/<int:recusa_id>/reprocessar")
    def reprocessar_recusa(recusa_id: int):
        try:
            dados = corpo_json_objeto()
            resultado = reconciliacao_svc.reprocessar(recusa_id, g.usuario["id"], dados.get("justificativa"))
            return jsonify(resultado), 409 if resultado.get("divergencia_payload") else 200
        except ReconciliacaoError as exc:
            return jsonify({"erro": str(exc)}), exc.status_code

    @bp.post("/api/pdv/recusas/<int:recusa_id>/encerrar")
    def encerrar_recusa(recusa_id: int):
        try:
            dados = corpo_json_objeto()
            return jsonify(reconciliacao_svc.encerrar(recusa_id, g.usuario["id"], dados.get("justificativa")))
        except ReconciliacaoError as exc:
            return jsonify({"erro": str(exc)}), exc.status_code

    return bp

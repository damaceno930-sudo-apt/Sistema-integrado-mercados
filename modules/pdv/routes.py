import sqlite3

from flask import Blueprint, current_app, g, jsonify, render_template, request

from core.http import corpo_json_objeto
from modules.cadastros.service import CadastrosError
from modules.pdv.service import PdvConflict, PdvError
from modules.pdv.reconciliacao_service import ReconciliacaoError
from modules.pdv.cancelamento_service import VendaCancelamentoError

MAX_CORPO_PDV_BYTES = 300_000


def criar_blueprint(cad_svc, pdv_svc, reconciliacao_svc=None, caixa_svc=None, cancelamento_svc=None) -> Blueprint:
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

    def _dados_recibo(venda_id: int):
        with pdv_svc.db.connect() as conn:
            venda = conn.execute(
                """SELECT v.*,u.nome AS operador_nome FROM vendas v
                   JOIN usuarios u ON u.id=v.operador_id WHERE v.id=?""", (int(venda_id),)
            ).fetchone()
            if not venda:
                raise LookupError("Venda não encontrada.")
            if int(venda["operador_id"]) != int(g.usuario["id"]) and str(g.usuario.get("perfil", "")).upper() not in {"GERENTE", "ADMIN"}:
                raise PermissionError("Somente o operador da venda ou um gerente pode consultar este recibo.")
            itens = conn.execute(
                """SELECT vi.id,vi.produto_id,vi.quantidade,vi.preco_unitario,vi.desconto_item,vi.total_item,
                          vi.cancelado,p.codigo_interno,p.ean_gtin,p.descricao,p.unidade
                   FROM venda_itens vi JOIN produtos p ON p.id=vi.produto_id
                   WHERE vi.venda_id=? ORDER BY vi.id""", (int(venda_id),)
            ).fetchall()
            pagamentos = conn.execute(
                "SELECT forma_pagamento,valor,parcelas,status_transacao FROM venda_pagamentos WHERE venda_id=? ORDER BY id",
                (int(venda_id),),
            ).fetchall()
        return {
            "tipo": "RECIBO_NAO_FISCAL",
            "aviso": "RECIBO NÃO FISCAL — SEM VALOR FISCAL",
            "venda": {"id": int(venda["id"]), "uuid_local": venda["uuid_local"],
                      "status": venda["status"], "terminal_id": venda["terminal_id"],
                      "operador_nome": venda["operador_nome"], "criado_em": venda["criado_em"],
                      "subtotal": float(venda["subtotal"]), "desconto": float(venda["desconto_valor"]),
                      "total": float(venda["total_liquido"]), "troco": float(venda["troco"]),
                      "valor_recebido": float(venda["valor_recebido"]) if "valor_recebido" in venda.keys() else None},
            "itens": [dict(item) for item in itens],
            "pagamentos": [dict(pg) for pg in pagamentos],
        }

    @bp.get("/api/pdv/vendas/<int:venda_id>/recibo")
    def obter_recibo_nao_fiscal(venda_id: int):
        """Retorna dados recuperáveis para impressão; não emite documento fiscal."""
        try:
            return jsonify(_dados_recibo(venda_id))
        except LookupError:
            return jsonify({"erro": "Venda não encontrada."}), 404
        except PermissionError as exc:
            return jsonify({"erro": str(exc)}), 403

    @bp.get("/api/pdv/vendas/<int:venda_id>/recibo/imprimir")
    def imprimir_recibo_nao_fiscal(venda_id: int):
        """Página HTML autenticada, otimizada para impressão em papel comum ou térmico."""
        try:
            return render_template("recibo_pdv_imprimir.html", recibo=_dados_recibo(venda_id))
        except LookupError:
            return jsonify({"erro": "Venda não encontrada."}), 404
        except PermissionError as exc:
            return jsonify({"erro": str(exc)}), 403

    @bp.post("/api/pdv/vendas/<int:venda_id>/cancelar")
    def cancelar_venda(venda_id: int):
        if cancelamento_svc is None:
            return jsonify({"erro": "Cancelamento integral não configurado."}), 501
        try:
            dados = corpo_json_objeto()
            resultado = cancelamento_svc.cancelar(
                venda_id, g.usuario["id"], dados.get("pin_gerente"), dados.get("motivo"),
                dados.get("sessao_caixa_id"),
            )
            return jsonify(resultado), 200 if resultado.get("duplicado") else 201
        except VendaCancelamentoError as exc:
            return jsonify({"erro": str(exc)}), 400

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

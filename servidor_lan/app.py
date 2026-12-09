import os
import sqlite3
from pathlib import Path
import re
from flask import Flask, g, jsonify, redirect, render_template, request
from werkzeug.exceptions import HTTPException
from database.db_manager import DatabaseManager
from core.autenticacao import AutenticacaoErro, ServicoAutenticacao
from core.painel import ServicoPainel
from core.versao import VERSAO
from core.auditoria_correcoes import AuditoriaErro, ServicoAuditoriaCorrecoes
from core.http import corpo_json_objeto as _corpo_json
from modules.crm.service import CrmError, CrmService
from modules.financeiro.service import FinanceiroError, FinanceiroService
from modules.cadastros.service import CadastrosError, CadastrosService
from modules.fiscal.service import FiscalError, FiscalService
from modules.pagamentos.service import PagamentosError, PagamentosNaoConfigurados, PagamentosService
from modules.configuracoes.service import ConfiguracoesError, ConfiguracoesService
from modules.pdv.routes import criar_blueprint as criar_blueprint_pdv
from modules.pdv.service import PdvService
from modules.pdv.reconciliacao_service import ReconciliacaoPdvService
from modules.pdv.cancelamento_service import VendaCancelamentoService
from modules.estoque.routes import criar_blueprint as criar_blueprint_inventario
from modules.estoque.service import InventarioService
from modules.caixa.service import CaixaService
from modules.caixa.routes import criar_blueprint as criar_blueprint_caixa
from modules.compras.service import ComprasService
from modules.compras.routes import criar_blueprint as criar_blueprint_compras


def obter_pasta_dados_servidor() -> Path:
    # Correção auditoria: "C:\ProgramData" sem escape gerava SyntaxWarning (vira erro em Python futuro);
    # SI_MERCADOS_DATA_DIR permite escolher a pasta; e, sem permissão em /var/lib (caso normal ao rodar como
    # usuário comum após instalar o .deb), usa a pasta do usuário em vez de falhar na partida.
    custom = os.environ.get("SI_MERCADOS_DATA_DIR")
    if custom:
        base = Path(custom)
    elif os.name == "nt":
        base = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "SistemaIntegradoMercados"
    else:
        base = Path("/var/lib/sistema-integrado-mercados")
        try:
            base.mkdir(parents=True, exist_ok=True)
            if not os.access(base, os.W_OK):
                raise PermissionError(str(base))
        except OSError:
            base = Path.home() / ".local" / "share" / "sistema-integrado-mercados"
    base.mkdir(parents=True, exist_ok=True)
    return base


# Rotas que qualquer um alcança sem login.
ENDPOINTS_PUBLICOS = {"status_lan", "raiz", "tela_login", "tela_erp", "tela_pdv", "login", "static"}
# Rotas que só exigem estar logado (sem permissão específica).
ENDPOINTS_SO_LOGIN = {"ficha_cliente", "logout", "quem_sou_eu", "trocar_minha_senha"}
# Permissão exigida por rota. Rota que não estiver em nenhuma das três listas é NEGADA (403),
# para que uma rota nova nunca nasça aberta por esquecimento.
PERMISSAO_POR_ENDPOINT = {
    "pdv_api.consulta_produto": "PDV_VENDA",
    "pdv_api.finalizar_venda": "PDV_VENDA",
    "pdv_api.obter_recibo_nao_fiscal": "PDV_VENDA",
    "pdv_api.imprimir_recibo_nao_fiscal": "PDV_VENDA",
    "pdv_api.cancelar_venda": "PAGAMENTO_ESTORNO",
    "caixa_api.sessao_atual": "PDV_VENDA",
    "caixa_api.abrir_sessao": "PDV_VENDA",
    "caixa_api.fechar_sessao": "CAIXA_FECHAMENTO",
    "caixa_api.relatorio_fechamento": "RELATORIOS_VER",
    "caixa_api.relatorio_fechamento_imprimir": "RELATORIOS_VER",
    "caixa_api.registrar_reforco": "CAIXA_REFORCO",
    "caixa_api.registrar_sangria": "CAIXA_SANGRIA",
    "compras_api.cadastrar_fornecedor": "COMPRAS_GERIR",
    "compras_api.listar_fornecedores": "COMPRAS_GERIR",
    "compras_api.criar_compra": "COMPRAS_GERIR",
    "compras_api.listar_compras": "COMPRAS_GERIR",
    "compras_api.obter_compra": "COMPRAS_GERIR",
    "compras_api.receber_compra": "COMPRAS_GERIR",
    "estoque_contagens_api.abrir": "ESTOQUE_MOVIMENTAR",
    "estoque_contagens_api.registrar_item": "ESTOQUE_MOVIMENTAR",
    "estoque_contagens_api.obter": "ESTOQUE_MOVIMENTAR",
    "estoque_contagens_api.aplicar": "ESTOQUE_MOVIMENTAR",
    "adicionar_identificador_produto": "CADASTROS_GERAIS",
    "definir_controle_lote_produto": "CADASTROS_GERAIS",
    "pdv_api.listar_recusas": "PDV_VENDAS_CONCILIAR",
    "pdv_api.obter_recusa": "PDV_VENDAS_CONCILIAR",
    "pdv_api.corrigir_recusa": "PDV_VENDAS_CONCILIAR",
    "pdv_api.reprocessar_recusa": "PDV_VENDAS_CONCILIAR",
    "pdv_api.encerrar_recusa": "PDV_VENDAS_CONCILIAR",
    "painel_resumo": "RELATORIOS_VER",
    "estoque_devolucao": "ESTOQUE_DEVOLUCAO",
    "estornar_pagamento": "PAGAMENTO_ESTORNO",
    "criar_cliente": "CADASTROS_GERAIS",
    "criar_produto": "CADASTROS_GERAIS",
    "criar_pagar": "FINANCEIRO_BAIXAR",
    "baixar_receber": "FINANCEIRO_BAIXAR",
    "baixar_pagar": "FINANCEIRO_BAIXAR",
    "criar_receber": "FINANCEIRO_BAIXAR",
    "cupom_conferencia": "PDV_VENDA",
    "autorizar_pagamento": "PDV_VENDA",
    "criar_usuario_config": "ADMIN_USUARIOS",
    "atualizar_permissoes_config": "ADMIN_USUARIOS",
    "backup_sqlite_config": "ADMIN_BACKUP_DADOS",
    "restaurar_backup_config": "ADMIN_BACKUP_DADOS",
    "exportar_csv_config": "ADMIN_BACKUP_DADOS",
    "importar_clientes_csv_config": "ADMIN_BACKUP_DADOS",
    "importar_produtos_csv_config": "ADMIN_BACKUP_DADOS",
}


def _token_da_requisicao() -> str | None:
    cab = request.headers.get("Authorization", "")
    partes = cab.split(None, 1)
    if len(partes) == 2 and partes[0].lower() == "bearer":
        return partes[1].strip()
    return None


def criar_app_servidor(db_path: str | None = None, schema_path: str | None = None) -> Flask:
    base_dir = Path(__file__).resolve().parent.parent
    db_file = db_path or str(obter_pasta_dados_servidor() / "mercado_lan.db")
    schema_file = schema_path or str(base_dir / "database" / "schema.sql")

    db = DatabaseManager(db_path=db_file, schema_path=schema_file)
    auditoria_svc = ServicoAuditoriaCorrecoes(db)
    crm_svc = CrmService(db)
    fin_svc = FinanceiroService(db)
    cad_svc = CadastrosService(db)
    fiscal_svc = FiscalService(db)
    pag_svc = PagamentosService(db)
    caixa_svc = CaixaService(db)
    compras_svc = ComprasService(db)
    cfg_svc = ConfiguracoesService(db)
    pdv_svc = PdvService(db)
    reconciliacao_svc = ReconciliacaoPdvService(db, pdv_svc)
    cancelamento_svc = VendaCancelamentoService(db)
    inventario_svc = InventarioService(db)
    auth_svc = ServicoAutenticacao(db)
    painel_svc = ServicoPainel(db)

    app = Flask(
        __name__,
        template_folder=str(base_dir / "templates"),
        static_folder=str(base_dir / "static"),
    )
    app.register_blueprint(criar_blueprint_pdv(cad_svc, pdv_svc, reconciliacao_svc, caixa_svc, cancelamento_svc))
    app.register_blueprint(criar_blueprint_caixa(caixa_svc, cfg_svc))
    app.register_blueprint(criar_blueprint_compras(compras_svc))
    app.register_blueprint(criar_blueprint_inventario(inventario_svc))

    @app.before_request
    def _exigir_login_e_permissao():
        endpoint = request.endpoint
        if endpoint in ENDPOINTS_PUBLICOS or not request.path.startswith("/api/"):
            return None

        # Instalação nova: o primeiro ADMIN é criado sem login (a regra "primeiro usuário = ADMIN com PIN"
        # fica no serviço). Depois que existe um usuário, essa exceção deixa de valer.
        if endpoint == "criar_usuario_config" and auth_svc.nenhum_usuario():
            g.usuario = None
            return None

        usuario = auth_svc.validar_token(_token_da_requisicao())
        if not usuario:
            resp = jsonify({"erro": "Autenticação necessária. Faça login em /api/login."})
            resp.status_code = 401
            resp.headers["WWW-Authenticate"] = "Bearer"
            return resp
        g.usuario = usuario

        if endpoint is None or endpoint in ENDPOINTS_SO_LOGIN:
            return None
        permissao = PERMISSAO_POR_ENDPOINT.get(endpoint)
        if permissao is None:
            return jsonify({"erro": "Rota sem permissão configurada; acesso negado."}), 403
        if not cfg_svc.usuario_tem_permissao(usuario["id"], permissao):
            return jsonify({"erro": f"Sem permissão para esta ação ({permissao})."}), 403
        return None

    @app.after_request
    def _cabecalhos_de_seguranca(resp):
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        if resp.mimetype == "text/html":
            # As telas só carregam scripts/estilos do próprio servidor (sem inline e sem CDN): funciona offline
            # e limita o estrago de qualquer texto indevido que apareça na página.
            resp.headers["Content-Security-Policy"] = (
                "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
            )
            resp.headers["X-Content-Type-Options"] = "nosniff"
            resp.headers["Referrer-Policy"] = "no-referrer"
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.post("/api/login")
    def login():
        d = _corpo_json()
        res = auth_svc.login(d.get("login"), d.get("senha"), d.get("terminal_id"))
        res["permissoes"] = cfg_svc.obter_usuario_com_permissoes(res["usuario"]["id"])["permissoes"]
        return jsonify(res)

    @app.post("/api/logout")
    def logout():
        auth_svc.logout(g.usuario["token_hash"])
        return jsonify({"status": "SESSAO_ENCERRADA"})

    @app.get("/api/eu")
    def quem_sou_eu():
        return jsonify(cfg_svc.obter_usuario_com_permissoes(g.usuario["id"]))

    @app.post("/api/minha-senha")
    def trocar_minha_senha():
        d = _corpo_json()
        return jsonify(
            auth_svc.trocar_senha(
                g.usuario["id"], d.get("senha_atual"), d.get("nova_senha"), manter_token_hash=g.usuario["token_hash"]
            )
        )

    @app.get("/api/status")
    def status_lan():
        # Correção auditoria: não revelar o caminho do banco a quem acessa a rota sem login.
        return jsonify({"status": "ONLINE_LAN", "modo": "100%_OFFLINE_LAN", "versao": VERSAO})

    @app.get("/")
    def raiz():
        return redirect("/erp")

    @app.get("/login")
    def tela_login():
        return render_template("login.html")

    @app.get("/erp")
    def tela_erp():
        return render_template("erp.html")

    @app.get("/pdv")
    def tela_pdv():
        terminal = request.args.get("terminal", "CAIXA-01")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", terminal):
            terminal = "CAIXA-01"
        return render_template("pdv.html", modo="servidor", terminal=terminal)

    @app.get("/api/painel/resumo")
    def painel_resumo():
        return jsonify(painel_svc.resumo())

    @app.post("/api/estoque/devolucao")
    def estoque_devolucao():
        try:
            d = _corpo_json()
            return jsonify(
                auditoria_svc.processar_devolucao_completa(
                    usuario_id=g.usuario["id"],  # da sessão; o "usuario_id" do corpo é ignorado
                    itens=d["itens"],
                    forma_ressarcimento=d["forma_ressarcimento"],
                    motivo=d["motivo"],
                    pin_gerente=d.get("pin_gerente"),
                    venda_origem_id=d.get("venda_origem_id"),
                    cliente_id=d.get("cliente_id"),
                    sessao_caixa_id=d.get("sessao_caixa_id"),
                    chave_idempotencia=d.get("chave_idempotencia") or request.headers.get("Idempotency-Key"),
                )
            ), 201
        except AuditoriaErro as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/pagamentos/estornar")
    def estornar_pagamento():
        try:
            d = _corpo_json()
            return jsonify(
                auditoria_svc.estornar_pagamento(
                    venda_pagamento_id=int(d["venda_pagamento_id"]),
                    pin_gerente=d.get("pin_gerente"),
                    motivo=d.get("motivo", "Estorno de pagamento"),
                    sessao_caixa_id=d.get("sessao_caixa_id"),
                    usuario_id=g.usuario["id"],  # da sessão; o "usuario_id" do corpo é ignorado
                )
            )
        except AuditoriaErro as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/clientes")
    def criar_cliente():
        try:
            return jsonify(crm_svc.cadastrar_cliente(_corpo_json())), 201
        except CrmError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.get("/api/clientes/<int:cliente_id>")
    def ficha_cliente(cliente_id: int):
        try:
            return jsonify(crm_svc.obter_ficha_cliente(cliente_id))
        except CrmError as exc:
            return jsonify({"erro": str(exc)}), 404

    @app.post("/api/financeiro/pagar")
    def criar_pagar():
        try:
            d = _corpo_json()
            chave = d.get("chave_idempotencia") or request.headers.get("Idempotency-Key")
            if not chave:
                return jsonify({"erro": "Informe chave_idempotencia ou o cabeçalho Idempotency-Key."}), 400
            return jsonify(
                fin_svc.criar_conta_pagar(
                    d["fornecedor_nome"], float(d["valor_total"]), d["data_vencimento_base"],
                    int(d.get("total_parcelas", 1)), d.get("documento_ref"), d.get("categoria", "MERCADORIA"),
                    usuario_id=g.usuario["id"], chave_idempotencia=chave,
                )
            ), 201
        except (FinanceiroError, KeyError, TypeError, ValueError) as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/financeiro/pagar/<int:conta_id>/baixar")
    def baixar_pagar(conta_id: int):
        try:
            d = _corpo_json()
            chave = d.get("chave_idempotencia") or request.headers.get("Idempotency-Key")
            if not chave:
                return jsonify({"erro": "Informe chave_idempotencia ou o cabeçalho Idempotency-Key."}), 400
            return jsonify(fin_svc.baixar_conta_pagar(
                conta_id, d.get("valor_pago"), usuario_id=g.usuario["id"], chave_idempotencia=chave
            ))
        except FinanceiroError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/financeiro/receber")
    def criar_receber():
        try:
            d = _corpo_json()
            chave = d.get("chave_idempotencia") or request.headers.get("Idempotency-Key")
            if not chave:
                return jsonify({"erro": "Informe chave_idempotencia ou o cabeçalho Idempotency-Key."}), 400
            return jsonify(fin_svc.criar_conta_receber(
                int(d["cliente_id"]), d["valor_total"], d["data_vencimento_base"],
                d.get("total_parcelas", 1), d.get("venda_id"), usuario_id=g.usuario["id"], chave_idempotencia=chave,
            )), 201
        except (FinanceiroError, KeyError, TypeError, ValueError) as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/financeiro/receber/<int:conta_id>/baixar")
    def baixar_receber(conta_id: int):
        try:
            d = _corpo_json()
            chave = d.get("chave_idempotencia") or request.headers.get("Idempotency-Key")
            if not chave:
                return jsonify({"erro": "Informe chave_idempotencia ou o cabeçalho Idempotency-Key."}), 400
            return jsonify(fin_svc.receber_conta(
                conta_id, d.get("valor_recebido"), usuario_id=g.usuario["id"], chave_idempotencia=chave
            ))
        except FinanceiroError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/produtos")
    def criar_produto():
        try:
            return jsonify(cad_svc.cadastrar_produto(_corpo_json())), 201
        except CadastrosError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/produtos/<int:produto_id>/identificadores")
    def adicionar_identificador_produto(produto_id: int):
        try:
            d = _corpo_json()
            return jsonify(cad_svc.adicionar_identificador(produto_id, d.get("codigo"), d.get("tipo", "OUTRO"))), 201
        except CadastrosError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.put("/api/produtos/<int:produto_id>/controle-lote-validade")
    def definir_controle_lote_produto(produto_id: int):
        try:
            d = _corpo_json()
            return jsonify(cad_svc.definir_controle_lote_validade(produto_id, d.get("habilitado")))
        except CadastrosError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.get("/api/fiscal/conferencia/<int:venda_id>")
    def cupom_conferencia(venda_id: int):
        try:
            return jsonify(fiscal_svc.gerar_cupom_nao_fiscal_conferencia(venda_id))
        except FiscalError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/pagamentos/autorizar")
    def autorizar_pagamento():
        try:
            return jsonify(pag_svc.autorizar_transacao(_corpo_json()))
        except PagamentosNaoConfigurados as exc:
            return jsonify({"erro": str(exc), "status_transacao": "NAO_CONFIGURADO"}), 501
        except PagamentosError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/config/usuarios")
    def criar_usuario_config():
        try:
            d = _corpo_json()
            return jsonify(
                cfg_svc.criar_usuario_admin(
                    dados=d,
                    pin_admin=d.get("pin_admin"),
                    permissoes_customizadas=d.get("permissoes"),
                )
            ), 201
        except ConfiguracoesError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.put("/api/config/usuarios/<int:usuario_id>/permissoes")
    def atualizar_permissoes_config(usuario_id: int):
        try:
            d = _corpo_json()
            return jsonify(
                cfg_svc.definir_permissoes_usuario(
                    usuario_alvo_id=usuario_id,
                    permissoes=d.get("permissoes") or {},
                    pin_admin=d.get("pin_admin") or "",
                    novo_perfil=d.get("novo_perfil"),
                    ativo=d.get("ativo"),
                )
            )
        except ConfiguracoesError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/config/backup")
    def backup_sqlite_config():
        try:
            d = _corpo_json()
            return jsonify(cfg_svc.gerar_backup_sqlite(d.get("destino_arquivo"))), 201
        except ConfiguracoesError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/config/backup/restaurar")
    def restaurar_backup_config():
        try:
            d = _corpo_json()
            return jsonify(cfg_svc.restaurar_backup_sqlite(d.get("arquivo_backup", ""), d.get("pin_admin") or ""))
        except ConfiguracoesError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/config/exportar-csv")
    def exportar_csv_config():
        try:
            d = _corpo_json()
            return jsonify(
                cfg_svc.exportar_tabela_csv(
                    tabela=d.get("tabela", ""),
                    caminho_csv=d.get("caminho_csv"),
                    delimitador=d.get("delimitador", ";"),
                )
            )
        except ConfiguracoesError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/config/importar-csv/clientes")
    def importar_clientes_csv_config():
        try:
            d = _corpo_json()
            return jsonify(
                cfg_svc.importar_clientes_csv(
                    caminho_csv=d.get("caminho_csv", ""),
                    pin_admin=d.get("pin_admin") or "",
                    delimitador=d.get("delimitador", ";"),
                )
            ), 201
        except ConfiguracoesError as exc:
            return jsonify({"erro": str(exc)}), 400

    @app.post("/api/config/importar-csv/produtos")
    def importar_produtos_csv_config():
        try:
            d = _corpo_json()
            return jsonify(
                cfg_svc.importar_produtos_csv(
                    caminho_csv=d.get("caminho_csv", ""),
                    pin_admin=d.get("pin_admin") or "",
                    delimitador=d.get("delimitador", ";"),
                )
            ), 201
        except ConfiguracoesError as exc:
            return jsonify({"erro": str(exc)}), 400

    # Correção auditoria: dados faltando/inválidos viravam HTTP 500 com página HTML; agora 400/409 em JSON.
    @app.errorhandler(KeyError)
    def _campo_ausente(exc):
        return jsonify({"erro": f"Campo obrigatório ausente: {exc.args[0] if exc.args else ''}"}), 400

    @app.errorhandler(ValueError)
    @app.errorhandler(TypeError)
    def _dado_invalido(exc):
        return jsonify({"erro": f"Dado inválido: {exc}"}), 400

    @app.errorhandler(sqlite3.IntegrityError)
    def _integridade(exc):
        return jsonify({"erro": f"Operação recusada por regra de integridade do banco: {exc}"}), 409

    @app.errorhandler(AutenticacaoErro)
    def _auth_erro(exc):
        return jsonify({"erro": str(exc)}), exc.status

    @app.errorhandler(HTTPException)
    def _http(exc):
        return jsonify({"erro": exc.description}), exc.code

    return app


if __name__ == "__main__":
    app_instance = criar_app_servidor()
    app_instance.run(
        host=os.environ.get("SI_MERCADOS_HOST", "0.0.0.0"),
        port=int(os.environ.get("SI_MERCADOS_PORT", "8000")),
        debug=False,
    )

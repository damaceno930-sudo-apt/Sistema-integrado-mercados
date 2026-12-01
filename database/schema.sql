PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS usuarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL,
    login TEXT NOT NULL UNIQUE,
    senha_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    pin_gerente_hash TEXT,
    pin_gerente_salt TEXT,
    perfil TEXT NOT NULL DEFAULT 'OPERADOR',
    ativo INTEGER NOT NULL DEFAULT 1,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usuarios_permissoes (
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    permissao TEXT NOT NULL,
    permitido INTEGER NOT NULL DEFAULT 1,
    atualizado_em TEXT NOT NULL,
    PRIMARY KEY (usuario_id, permissao)
);

CREATE TABLE IF NOT EXISTS vendedores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    nome TEXT NOT NULL,
    cpf_cnpj TEXT,
    comissao_percentual REAL NOT NULL DEFAULT 0.0,
    desconto_max_percentual REAL NOT NULL DEFAULT 0.0,
    ativo INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS logs_auditoria (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    autorizador_id INTEGER REFERENCES usuarios(id),
    acao TEXT NOT NULL,
    entidade TEXT NOT NULL,
    registro_id TEXT NOT NULL,
    detalhes TEXT,
    criado_em TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS listas_preco (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL UNIQUE,
    descricao TEXT,
    tipo_ajuste TEXT NOT NULL DEFAULT 'FIXO',
    percentual_padrao REAL NOT NULL DEFAULT 0.0,
    ativa INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS produtos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo_interno TEXT NOT NULL UNIQUE,
    ean_gtin TEXT UNIQUE,
    descricao TEXT NOT NULL,
    unidade TEXT NOT NULL DEFAULT 'UN',
    ncm TEXT NOT NULL DEFAULT '00000000',
    cest TEXT,
    cfop_padrao TEXT NOT NULL DEFAULT '5102',
    origem_mercadoria TEXT NOT NULL DEFAULT '0',
    preco_custo REAL NOT NULL DEFAULT 0.0,
    preco_venda REAL NOT NULL DEFAULT 0.0,
    estoque_atual REAL NOT NULL DEFAULT 0.0,
    estoque_minimo REAL NOT NULL DEFAULT 0.0,
    permite_fracionado INTEGER NOT NULL DEFAULT 0,
    ativo INTEGER NOT NULL DEFAULT 1,
    atualizado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lista_preco_itens (
    lista_id INTEGER NOT NULL REFERENCES listas_preco(id) ON DELETE CASCADE,
    produto_id INTEGER NOT NULL REFERENCES produtos(id) ON DELETE CASCADE,
    preco_unitario REAL NOT NULL,
    PRIMARY KEY (lista_id, produto_id)
);

CREATE TABLE IF NOT EXISTS estoque_kardex (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    produto_id INTEGER NOT NULL REFERENCES produtos(id),
    tipo_movimento TEXT NOT NULL,
    quantidade REAL NOT NULL,
    custo_unitario REAL NOT NULL DEFAULT 0.0,
    saldo_apos REAL NOT NULL,
    referencia_tipo TEXT,
    referencia_id INTEGER,
    observacao TEXT,
    criado_em TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_kardex_produto_data ON estoque_kardex(produto_id, criado_em);

CREATE TABLE IF NOT EXISTS clientes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL,
    cpf_cnpj TEXT UNIQUE,
    telefone TEXT,
    email TEXT,
    endereco TEXT,
    lista_preco_id INTEGER REFERENCES listas_preco(id) ON DELETE SET NULL,
    limite_credito REAL NOT NULL DEFAULT 0.0,
    saldo_devedor REAL NOT NULL DEFAULT 0.0,
    bloqueado_crediario INTEGER NOT NULL DEFAULT 0,
    ticket_medio REAL NOT NULL DEFAULT 0.0,
    total_gasto_acumulado REAL NOT NULL DEFAULT 0.0,
    ultima_compra_em TEXT,
    data_nascimento TEXT,
    observacoes_crm TEXT,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS crm_interacoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id) ON DELETE CASCADE,
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    tipo TEXT NOT NULL,
    resumo TEXT NOT NULL,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS caixas_sessoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    terminal_id TEXT NOT NULL,
    operador_id INTEGER NOT NULL REFERENCES usuarios(id),
    valor_abertura REAL NOT NULL DEFAULT 0.0,
    valor_informado_fechamento REAL,
    valor_esperado_dinheiro REAL,
    quebra_caixa REAL,
    observacoes TEXT,
    status TEXT NOT NULL DEFAULT 'ABERTA',
    aberto_em TEXT NOT NULL,
    fechado_em TEXT
);

CREATE TABLE IF NOT EXISTS caixas_movimentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sessao_id INTEGER NOT NULL REFERENCES caixas_sessoes(id),
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    tipo TEXT NOT NULL,
    valor REAL NOT NULL,
    motivo TEXT,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vendas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid_local TEXT,
    sessao_caixa_id INTEGER REFERENCES caixas_sessoes(id),
    terminal_id TEXT NOT NULL DEFAULT 'CAIXA-01',
    operador_id INTEGER NOT NULL REFERENCES usuarios(id),
    vendedor_id INTEGER REFERENCES vendedores(id),
    cliente_id INTEGER REFERENCES clientes(id),
    subtotal REAL NOT NULL DEFAULT 0.0,
    desconto_percentual REAL NOT NULL DEFAULT 0.0,
    desconto_valor REAL NOT NULL DEFAULT 0.0,
    total_liquido REAL NOT NULL DEFAULT 0.0,
    troco REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'FINALIZADA',
    criado_em TEXT NOT NULL,
    finalizado_em TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_vendas_uuid_local
ON vendas(uuid_local) WHERE uuid_local IS NOT NULL;

CREATE TABLE IF NOT EXISTS venda_itens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    venda_id INTEGER NOT NULL REFERENCES vendas(id) ON DELETE CASCADE,
    produto_id INTEGER NOT NULL REFERENCES produtos(id),
    quantidade REAL NOT NULL,
    preco_unitario REAL NOT NULL,
    desconto_item REAL NOT NULL DEFAULT 0.0,
    total_item REAL NOT NULL,
    cancelado INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS venda_pagamentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    venda_id INTEGER NOT NULL REFERENCES vendas(id) ON DELETE CASCADE,
    forma_pagamento TEXT NOT NULL,
    valor REAL NOT NULL,
    parcelas INTEGER NOT NULL DEFAULT 1,
    adquirente_nome TEXT,
    bandeira TEXT,
    nsu_autorizacao TEXT,
    status_transacao TEXT NOT NULL DEFAULT 'APROVADA'
);

CREATE TABLE IF NOT EXISTS documentos_fiscais (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    venda_id INTEGER NOT NULL REFERENCES vendas(id),
    modelo TEXT NOT NULL,
    serie TEXT NOT NULL DEFAULT '1',
    numero INTEGER NOT NULL DEFAULT 0,
    chave_acesso TEXT,
    tipo_emissao TEXT NOT NULL DEFAULT '1',
    status_sefaz TEXT NOT NULL DEFAULT 'PENDENTE',
    xml_conteudo TEXT,
    motivo_status TEXT,
    emitido_em TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_doc_fiscal_venda ON documentos_fiscais(venda_id, modelo);

CREATE TABLE IF NOT EXISTS contas_pagar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fornecedor_nome TEXT NOT NULL,
    documento_ref TEXT,
    categoria TEXT NOT NULL DEFAULT 'MERCADORIA',
    numero_parcela INTEGER NOT NULL DEFAULT 1,
    total_parcelas INTEGER NOT NULL DEFAULT 1,
    valor_original REAL NOT NULL,
    valor_pago REAL NOT NULL DEFAULT 0.0,
    data_vencimento TEXT NOT NULL,
    data_pagamento TEXT,
    status TEXT NOT NULL DEFAULT 'ABERTA',
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contas_receber (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id),
    venda_id INTEGER REFERENCES vendas(id),
    numero_parcela INTEGER NOT NULL DEFAULT 1,
    total_parcelas INTEGER NOT NULL DEFAULT 1,
    valor_original REAL NOT NULL,
    valor_recebido REAL NOT NULL DEFAULT 0.0,
    data_vencimento TEXT NOT NULL,
    data_recebimento TEXT,
    status TEXT NOT NULL DEFAULT 'ABERTA',
    criado_em TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cr_cliente_status ON contas_receber(cliente_id, status, data_vencimento);

-- Autenticação (1.1.0): sessões por token (só o hash do token é guardado) e limite de tentativas de login.
CREATE TABLE IF NOT EXISTS sessoes (
    token_hash TEXT PRIMARY KEY,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    terminal_id TEXT,
    criado_em TEXT NOT NULL,
    ultimo_uso_em TEXT NOT NULL,
    expira_em TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sessoes_usuario ON sessoes(usuario_id);

CREATE TABLE IF NOT EXISTS login_tentativas (
    login TEXT PRIMARY KEY,
    falhas INTEGER NOT NULL DEFAULT 0,
    ultima_falha_em TEXT NOT NULL,
    bloqueado_ate TEXT
);

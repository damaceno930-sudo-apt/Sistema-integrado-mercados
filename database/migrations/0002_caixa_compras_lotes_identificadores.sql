-- Melhorias operacionais aprovadas: ciclo de caixa, compras/recebimentos, lotes/validade,
-- FEFO e códigos de produto adicionais. Nunca editar esta migração após aplicada.

-- Não chamar pagamento em dinheiro de aprovação externa de adquirente.
CREATE TABLE venda_pagamentos_nova (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    venda_id INTEGER NOT NULL REFERENCES vendas(id) ON DELETE CASCADE,
    forma_pagamento TEXT NOT NULL,
    valor REAL NOT NULL,
    parcelas INTEGER NOT NULL DEFAULT 1,
    adquirente_nome TEXT,
    bandeira TEXT,
    nsu_autorizacao TEXT,
    status_transacao TEXT NOT NULL DEFAULT 'REGISTRADO'
);
INSERT INTO venda_pagamentos_nova (
    id, venda_id, forma_pagamento, valor, parcelas, adquirente_nome, bandeira, nsu_autorizacao, status_transacao
)
SELECT id, venda_id, forma_pagamento, valor, parcelas, adquirente_nome, bandeira, nsu_autorizacao,
       CASE WHEN UPPER(forma_pagamento)='DINHEIRO' AND UPPER(status_transacao)='APROVADA'
            THEN 'RECEBIDO_DINHEIRO' ELSE status_transacao END
FROM venda_pagamentos;
DROP TABLE venda_pagamentos;
ALTER TABLE venda_pagamentos_nova RENAME TO venda_pagamentos;

ALTER TABLE caixas_sessoes ADD COLUMN totais_esperados_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE caixas_sessoes ADD COLUMN totais_informados_json TEXT;
ALTER TABLE caixas_sessoes ADD COLUMN justificativa_fechamento TEXT;
ALTER TABLE caixas_sessoes ADD COLUMN fechado_por INTEGER REFERENCES usuarios(id) ON DELETE SET NULL;
ALTER TABLE caixas_sessoes ADD COLUMN autorizador_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL;
CREATE UNIQUE INDEX idx_caixa_uma_sessao_aberta_terminal_operador
    ON caixas_sessoes(terminal_id, operador_id) WHERE status='ABERTA';
CREATE INDEX idx_caixa_sessoes_operador_data ON caixas_sessoes(operador_id, aberto_em DESC);
ALTER TABLE caixas_movimentos ADD COLUMN autorizador_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL;

CREATE TABLE fornecedores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL,
    cnpj TEXT,
    telefone TEXT,
    email TEXT,
    ativo INTEGER NOT NULL DEFAULT 1 CHECK (ativo IN (0,1)),
    criado_em TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    atualizado_em TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE UNIQUE INDEX idx_fornecedores_cnpj_unico ON fornecedores(cnpj) WHERE cnpj IS NOT NULL;
CREATE INDEX idx_fornecedores_nome ON fornecedores(nome COLLATE NOCASE);

ALTER TABLE produtos ADD COLUMN controla_lote_validade INTEGER NOT NULL DEFAULT 0 CHECK (controla_lote_validade IN (0,1));
CREATE TABLE produto_identificadores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    produto_id INTEGER NOT NULL REFERENCES produtos(id) ON DELETE CASCADE,
    codigo TEXT NOT NULL UNIQUE,
    tipo TEXT NOT NULL DEFAULT 'OUTRO' CHECK (tipo IN ('EAN_GTIN','SKU','QR','OUTRO')),
    criado_em TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_produto_identificadores_produto ON produto_identificadores(produto_id);

CREATE TABLE compras (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fornecedor_id INTEGER NOT NULL REFERENCES fornecedores(id),
    documento_ref TEXT,
    status TEXT NOT NULL DEFAULT 'ABERTA' CHECK (status IN ('ABERTA','RECEBIDA_PARCIAL','RECEBIDA','CANCELADA')),
    observacoes TEXT,
    criado_por INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    criado_em TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    atualizado_em TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_compras_fornecedor_status ON compras(fornecedor_id,status,criado_em);

CREATE TABLE compras_itens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    compra_id INTEGER NOT NULL REFERENCES compras(id) ON DELETE CASCADE,
    produto_id INTEGER NOT NULL REFERENCES produtos(id),
    quantidade_pedida REAL NOT NULL CHECK (quantidade_pedida > 0),
    quantidade_recebida REAL NOT NULL DEFAULT 0 CHECK (quantidade_recebida >= 0),
    custo_unitario REAL NOT NULL CHECK (custo_unitario >= 0),
    UNIQUE(compra_id,produto_id)
);
CREATE INDEX idx_compras_itens_compra ON compras_itens(compra_id);

CREATE TABLE compras_recebimentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    compra_id INTEGER NOT NULL REFERENCES compras(id),
    chave_idempotencia TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('ACEITO','RECUSADO')),
    total REAL NOT NULL CHECK (total >= 0),
    data_vencimento_base TEXT,
    total_parcelas INTEGER NOT NULL DEFAULT 1 CHECK (total_parcelas BETWEEN 1 AND 120),
    observacoes TEXT,
    recebido_por INTEGER NOT NULL REFERENCES usuarios(id),
    recebido_em TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_compras_recebimentos_compra ON compras_recebimentos(compra_id,recebido_em);

CREATE TABLE estoque_lotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    produto_id INTEGER NOT NULL REFERENCES produtos(id),
    compra_recebimento_id INTEGER REFERENCES compras_recebimentos(id),
    lote_codigo TEXT NOT NULL,
    data_validade TEXT,
    custo_unitario REAL NOT NULL DEFAULT 0 CHECK (custo_unitario >= 0),
    quantidade_recebida REAL NOT NULL CHECK (quantidade_recebida >= 0),
    quantidade_disponivel REAL NOT NULL CHECK (quantidade_disponivel >= 0),
    origem TEXT NOT NULL DEFAULT 'RECEBIMENTO' CHECK (origem IN ('RECEBIMENTO','SALDO_LEGADO','AJUSTE')),
    criado_em TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    CHECK (data_validade IS NULL OR date(data_validade) IS NOT NULL)
);
CREATE UNIQUE INDEX idx_estoque_lote_recebimento
    ON estoque_lotes(compra_recebimento_id, produto_id, lote_codigo, COALESCE(data_validade,''))
    WHERE compra_recebimento_id IS NOT NULL;
CREATE INDEX idx_estoque_lote_fefo
    ON estoque_lotes(produto_id, data_validade, id) WHERE quantidade_disponivel > 0;
ALTER TABLE estoque_kardex ADD COLUMN lote_id INTEGER REFERENCES estoque_lotes(id) ON DELETE SET NULL;

CREATE TABLE venda_lotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    venda_item_id INTEGER NOT NULL REFERENCES venda_itens(id) ON DELETE CASCADE,
    lote_id INTEGER NOT NULL REFERENCES estoque_lotes(id),
    quantidade REAL NOT NULL CHECK (quantidade > 0),
    UNIQUE(venda_item_id,lote_id)
);
CREATE INDEX idx_venda_lotes_lote ON venda_lotes(lote_id);

ALTER TABLE contas_pagar ADD COLUMN fornecedor_id INTEGER REFERENCES fornecedores(id) ON DELETE SET NULL;
ALTER TABLE contas_pagar ADD COLUMN recebimento_id INTEGER REFERENCES compras_recebimentos(id) ON DELETE RESTRICT;
CREATE UNIQUE INDEX idx_contas_pagar_recebimento_parcela
    ON contas_pagar(recebimento_id,numero_parcela) WHERE recebimento_id IS NOT NULL;
CREATE INDEX idx_contas_pagar_fornecedor_status ON contas_pagar(fornecedor_id,status,data_vencimento);

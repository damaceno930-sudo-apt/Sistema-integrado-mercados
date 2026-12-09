CREATE TABLE devolucoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    venda_origem_id INTEGER REFERENCES vendas(id),
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    autorizador_id INTEGER NOT NULL REFERENCES usuarios(id),
    sessao_caixa_id INTEGER REFERENCES caixas_sessoes(id),
    forma_ressarcimento TEXT NOT NULL CHECK (forma_ressarcimento IN ('ABATER_CREDIARIO','CREDITO_LOJA','DINHEIRO','TROCA_DIRETA')),
    valor_total_centavos INTEGER NOT NULL DEFAULT 0 CHECK (valor_total_centavos >= 0),
    motivo TEXT NOT NULL,
    chave_idempotencia TEXT UNIQUE,
    payload_hash TEXT,
    resultado_json TEXT,
    criado_em TEXT NOT NULL
);

CREATE TABLE devolucao_itens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    devolucao_id INTEGER NOT NULL REFERENCES devolucoes(id) ON DELETE RESTRICT,
    venda_item_id INTEGER REFERENCES venda_itens(id),
    produto_id INTEGER NOT NULL REFERENCES produtos(id),
    lote_id INTEGER REFERENCES estoque_lotes(id),
    quantidade REAL NOT NULL CHECK (quantidade > 0),
    valor_centavos INTEGER NOT NULL CHECK (valor_centavos >= 0),
    criado_em TEXT NOT NULL
);

CREATE INDEX idx_devolucoes_venda ON devolucoes(venda_origem_id, id);
CREATE INDEX idx_devolucao_itens_venda_item ON devolucao_itens(venda_item_id, id);

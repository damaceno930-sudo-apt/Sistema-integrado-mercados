CREATE TABLE inventario_contagens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    estado TEXT NOT NULL CHECK (estado IN ('ABERTA','APLICADA')),
    ator_id INTEGER NOT NULL REFERENCES usuarios(id),
    aberta_em TEXT NOT NULL,
    aplicada_em TEXT,
    aplicada_por INTEGER REFERENCES usuarios(id),
    autorizador_id INTEGER REFERENCES usuarios(id),
    observacao TEXT NOT NULL DEFAULT '',
    motivo_aplicacao TEXT
);

CREATE TABLE inventario_contagem_itens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    contagem_id INTEGER NOT NULL REFERENCES inventario_contagens(id) ON DELETE CASCADE,
    produto_id INTEGER NOT NULL REFERENCES produtos(id),
    saldo_snapshot REAL NOT NULL CHECK (saldo_snapshot >= 0),
    quantidade_contada REAL NOT NULL CHECK (quantidade_contada >= 0),
    contado_por INTEGER NOT NULL REFERENCES usuarios(id),
    contado_em TEXT NOT NULL,
    UNIQUE (contagem_id, produto_id)
);

CREATE INDEX idx_inventario_contagens_estado ON inventario_contagens(estado, aberta_em);
CREATE INDEX idx_inventario_itens_produto ON inventario_contagem_itens(produto_id);

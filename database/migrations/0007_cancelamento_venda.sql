CREATE TABLE venda_cancelamentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    venda_id INTEGER NOT NULL UNIQUE REFERENCES vendas(id),
    ator_usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    autorizador_usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    motivo TEXT NOT NULL,
    valor REAL NOT NULL CHECK (valor >= 0),
    sessao_caixa_id INTEGER NOT NULL REFERENCES caixas_sessoes(id),
    criado_em TEXT NOT NULL
);

CREATE INDEX idx_venda_cancelamentos_data ON venda_cancelamentos(criado_em);

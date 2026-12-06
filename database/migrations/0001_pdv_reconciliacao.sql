-- Versiona a criação do fluxo central de conciliação do PDV.
-- Aplicada em transação pelo DatabaseManager; não altera nem remove dados existentes.
CREATE TABLE IF NOT EXISTS pdv_vendas_recusadas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid_local TEXT NOT NULL UNIQUE,
    terminal_id TEXT NOT NULL,
    operador_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    payload_original_json TEXT NOT NULL,
    payload_corrigido_json TEXT,
    versao_correcao INTEGER NOT NULL DEFAULT 0,
    codigo_http_original INTEGER NOT NULL,
    motivo_original TEXT NOT NULL,
    motivo_ultima_tentativa TEXT,
    status TEXT NOT NULL DEFAULT 'ABERTA'
        CHECK (status IN ('ABERTA', 'CONCILIADA', 'RESOLVIDA_SEM_REENVIO')),
    criada_em TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    atualizada_em TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    resolvida_por INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    resolvida_em TEXT,
    venda_id INTEGER REFERENCES vendas(id) ON DELETE SET NULL,
    justificativa_resolucao TEXT
);

CREATE INDEX IF NOT EXISTS idx_pdv_recusadas_status_data
    ON pdv_vendas_recusadas(status, criada_em);
CREATE INDEX IF NOT EXISTS idx_pdv_recusadas_terminal_data
    ON pdv_vendas_recusadas(terminal_id, criada_em);

CREATE TABLE IF NOT EXISTS pdv_vendas_recusadas_correcoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recusa_id INTEGER NOT NULL REFERENCES pdv_vendas_recusadas(id) ON DELETE RESTRICT,
    versao INTEGER NOT NULL,
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    justificativa TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    criada_em TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE(recusa_id, versao)
);

CREATE INDEX IF NOT EXISTS idx_pdv_recusadas_correcoes_data
    ON pdv_vendas_recusadas_correcoes(recusa_id, versao);

CREATE TABLE IF NOT EXISTS pdv_vendas_recusadas_eventos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recusa_id INTEGER NOT NULL REFERENCES pdv_vendas_recusadas(id) ON DELETE CASCADE,
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    acao TEXT NOT NULL,
    justificativa TEXT,
    detalhes TEXT,
    criado_em TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE INDEX IF NOT EXISTS idx_pdv_recusadas_eventos_data
    ON pdv_vendas_recusadas_eventos(recusa_id, criado_em, id);

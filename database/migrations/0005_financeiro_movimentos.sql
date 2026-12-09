-- Movimentações financeiras auditáveis: registros somente de inclusão.
CREATE TABLE financeiro_movimentos_ap (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conta_pagar_id INTEGER NOT NULL REFERENCES contas_pagar(id) ON DELETE RESTRICT,
    valor_centavos INTEGER NOT NULL CHECK (valor_centavos > 0),
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE RESTRICT,
    criado_em TEXT NOT NULL,
    chave_idempotencia TEXT UNIQUE,
    payload_hash TEXT NOT NULL CHECK (length(payload_hash) = 64),
    resultado_json TEXT NOT NULL CHECK (json_valid(resultado_json))
);
CREATE INDEX idx_fin_mov_ap_conta_data ON financeiro_movimentos_ap(conta_pagar_id, criado_em);
CREATE TRIGGER financeiro_mov_ap_sem_update BEFORE UPDATE ON financeiro_movimentos_ap
BEGIN SELECT RAISE(ABORT, 'movimentos financeiros são imutáveis'); END;
CREATE TRIGGER financeiro_mov_ap_sem_delete BEFORE DELETE ON financeiro_movimentos_ap
BEGIN SELECT RAISE(ABORT, 'movimentos financeiros são imutáveis'); END;

CREATE TABLE financeiro_movimentos_ar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conta_receber_id INTEGER NOT NULL REFERENCES contas_receber(id) ON DELETE RESTRICT,
    valor_centavos INTEGER NOT NULL CHECK (valor_centavos > 0),
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE RESTRICT,
    criado_em TEXT NOT NULL,
    chave_idempotencia TEXT UNIQUE,
    payload_hash TEXT NOT NULL CHECK (length(payload_hash) = 64),
    resultado_json TEXT NOT NULL CHECK (json_valid(resultado_json))
);
CREATE INDEX idx_fin_mov_ar_conta_data ON financeiro_movimentos_ar(conta_receber_id, criado_em);
CREATE TRIGGER financeiro_mov_ar_sem_update BEFORE UPDATE ON financeiro_movimentos_ar
BEGIN SELECT RAISE(ABORT, 'movimentos financeiros são imutáveis'); END;
CREATE TRIGGER financeiro_mov_ar_sem_delete BEFORE DELETE ON financeiro_movimentos_ar
BEGIN SELECT RAISE(ABORT, 'movimentos financeiros são imutáveis'); END;

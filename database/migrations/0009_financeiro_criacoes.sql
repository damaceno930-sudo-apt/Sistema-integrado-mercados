CREATE TABLE financeiro_criacoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo_conta TEXT NOT NULL CHECK (tipo_conta IN ('PAGAR','RECEBER')),
    chave_idempotencia TEXT NOT NULL UNIQUE,
    payload_hash TEXT NOT NULL,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    resultado_json TEXT NOT NULL,
    criado_em TEXT NOT NULL
);

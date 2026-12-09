-- Torna detectável a reutilização de uma chave de recebimento com conteúdo divergente.
ALTER TABLE compras_recebimentos ADD COLUMN payload_hash TEXT;

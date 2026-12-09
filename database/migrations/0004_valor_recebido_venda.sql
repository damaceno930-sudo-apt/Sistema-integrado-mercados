-- Persistir explicitamente o valor entregue no fechamento da venda.
-- Em vendas antigas, recebido = líquido + troco; pagamentos legados sem troco
-- permanecem com recebido igual ao total líquido.
ALTER TABLE vendas ADD COLUMN valor_recebido REAL NOT NULL DEFAULT 0;
UPDATE vendas SET valor_recebido=ROUND(total_liquido+troco,2);

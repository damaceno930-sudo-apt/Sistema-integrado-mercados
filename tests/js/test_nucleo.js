// Testes do núcleo do PDV (rodam com: node tests/js/test_nucleo.js). Saem com código != 0 se algo falhar.
const assert = require("assert");
const N = require("../../static/js/nucleo.js");

let total = 0;
function t(nome, fn) { try { fn(); total++; } catch (e) { console.error("FALHOU:", nome, "\n ", e.message); process.exitCode = 1; } }

t("formatarBRL", () => {
  assert.strictEqual(N.formatarBRL(0), "R$ 0,00");
  assert.strictEqual(N.formatarBRL(5), "R$ 0,05");
  assert.strictEqual(N.formatarBRL(123456), "R$ 1.234,56");
  assert.strictEqual(N.formatarBRL(100000000), "R$ 1.000.000,00");
});
t("formatarQtd", () => {
  assert.strictEqual(N.formatarQtd(350, "KG"), "0,350 kg");
  assert.strictEqual(N.formatarQtd(3000, "UN"), "3");
  assert.strictEqual(N.formatarQtd(2500, "UN"), "2,5");
});
t("parseQuantidade", () => {
  assert.strictEqual(N.parseQuantidade("3"), 3);
  assert.strictEqual(N.parseQuantidade("0,5"), 0.5);
  assert.strictEqual(N.parseQuantidade("1.250"), 1.25);
  for (const ruim of ["0", "-1", "abc", "", "10000", "1,2345", "3x"]) assert.strictEqual(N.parseQuantidade(ruim), null, ruim);
});
t("parseValorBR", () => {
  assert.strictEqual(N.parseValorBR("50"), 5000);
  assert.strictEqual(N.parseValorBR("50,5"), 5050);
  assert.strictEqual(N.parseValorBR("R$ 1.234,56"), 123456);
  assert.strictEqual(N.parseValorBR("12.50"), 1250);
  for (const ruim of ["", "abc", "1,234", "-5"]) assert.strictEqual(N.parseValorBR(ruim), null, ruim);
});
t("dvEan13Valido", () => {
  assert.ok(N.dvEan13Valido("7891000100103"));
  assert.ok(!N.dvEan13Valido("7891000100104"));
  assert.ok(!N.dvEan13Valido("123"));
});
t("validarCpf", () => {
  assert.ok(N.validarCpf("529.982.247-25"));
  assert.ok(!N.validarCpf("529.982.247-24"));
  assert.ok(!N.validarCpf("111.111.111-11"));
  assert.ok(!N.validarCpf("123"));
  assert.strictEqual(N.formatarCpf("52998224725"), "529.982.247-25");
});
t("interpretarEntrada: leitura direta e multiplicador", () => {
  assert.deepStrictEqual(N.interpretarEntrada("7891000100103"), { tipo: "codigo", codigo: "7891000100103", qtd: null, balanca: null });
  const m = N.interpretarEntrada("3*7891000100103");
  assert.strictEqual(m.qtd, 3); assert.strictEqual(m.codigo, "7891000100103");
  assert.strictEqual(N.interpretarEntrada(" 0,5 * 789 ").qtd, 0.5);
  assert.strictEqual(N.interpretarEntrada("").tipo, "vazio");
  assert.strictEqual(N.interpretarEntrada("0*789").tipo, "erro");
  assert.strictEqual(N.interpretarEntrada("abc*789").tipo, "erro");
  assert.strictEqual(N.interpretarEntrada("https://loja.local/p?id=12$34").codigo, "https://loja.local/p?id=12$34");
  assert.strictEqual(N.interpretarEntrada("x".repeat(128)).tipo, "codigo");
  assert.strictEqual(N.interpretarEntrada("x".repeat(129)).tipo, "erro");
  assert.strictEqual(N.interpretarEntrada("QR\tCODE").tipo, "erro");
});
t("interpretarEntrada: etiqueta de balança (prefixo 2)", () => {
  const r = N.interpretarEntrada("2001000000150");
  assert.deepStrictEqual(r.balanca, { codigoProduto: "001000", valorCent: 15 });
  assert.strictEqual(N.interpretarEntrada("2001234012345").balanca.valorCent, 1234);
  assert.strictEqual(N.interpretarEntrada("7891000100103").balanca, null);       // não começa com 2
  assert.strictEqual(N.interpretarEntrada("200100000015").balanca, null);        // 12 dígitos
  assert.strictEqual(N.interpretarEntrada("3*2001000000150").tipo, "erro");      // balança não multiplica
});
t("pesoDaEtiqueta", () => {
  assert.strictEqual(N.pesoDaEtiqueta(1050, 3000), 350);   // R$10,50 a R$30,00/kg = 0,350 kg
  assert.strictEqual(N.pesoDaEtiqueta(1050, 0), 0);
});
t("venda: adicionar, cancelar, total, volumes, troco", () => {
  const v = N.novaVenda();
  const arroz = { id: 1, ean_gtin: "7891000100103", codigo_interno: "A1", descricao: "Arroz 5kg", unidade: "UN", preco_venda: 27.9 };
  const pao = { id: 2, ean_gtin: null, codigo_interno: "P1", descricao: "Pão", unidade: "KG", preco_venda: 30 };
  const a = N.adicionarItem(v, arroz, 3000);
  assert.strictEqual(a.subCent, 8370);
  const b = N.adicionarItem(v, pao, 350);
  assert.strictEqual(b.subCent, 1050);
  assert.strictEqual(b.codigo, "P1");
  assert.strictEqual(N.totalCent(v), 9420);
  assert.strictEqual(N.volumes(v), 2);
  assert.strictEqual(v.ultimo, 2);
  assert.ok(N.cancelarItem(v, 2));
  assert.strictEqual(N.cancelarItem(v, 2), null);          // já cancelado
  assert.strictEqual(N.cancelarItem(v, 99), null);         // inexistente
  assert.strictEqual(N.totalCent(v), 8370);
  assert.strictEqual(v.ultimo, 1);
  assert.strictEqual(N.trocoCent(8370, 10000), 1630);
  assert.strictEqual(N.trocoCent(8370, 5000), 0);
});
t("sem erro de ponto flutuante (0,1 + 0,2)", () => {
  const v = N.novaVenda();
  N.adicionarItem(v, { id: 1, codigo_interno: "X", descricao: "x", preco_venda: 0.1 }, 1000);
  N.adicionarItem(v, { id: 2, codigo_interno: "Y", descricao: "y", preco_venda: 0.2 }, 1000);
  assert.strictEqual(N.totalCent(v), 30);
});
t("montarPayload só leva itens ativos", () => {
  const v = N.novaVenda();
  N.adicionarItem(v, { id: 1, ean_gtin: "789", codigo_interno: "A", descricao: "A", unidade: "UN", preco_venda: 10 }, 2000);
  N.adicionarItem(v, { id: 2, ean_gtin: "790", codigo_interno: "B", descricao: "B", unidade: "UN", preco_venda: 5 }, 1000);
  N.cancelarItem(v, 2);
  v.cpf = "52998224725";
  const p = N.montarPayload(v, { uuid: "u-1", terminalId: "CAIXA-01", sessaoCaixaId: 9, trocoCent: 500, recebidoCent: 2500, pagamentos: [{ forma: "DINHEIRO", valorCent: 2000 }] });
  assert.strictEqual(p.itens.length, 1);
  assert.deepStrictEqual(p.itens[0], { produto_id: 1, codigo: "789", descricao: "A", quantidade: 2, preco_unitario: 10 });
  assert.strictEqual(p.total, 20); assert.strictEqual(p.valor_recebido_dinheiro, 25); assert.strictEqual(p.troco, 5); assert.strictEqual(p.cpf_consumidor, "52998224725");
  assert.deepStrictEqual(p.pagamentos, [{ forma_pagamento: "DINHEIRO", valor: 20 }]);
  assert.strictEqual(p.sessao_caixa_id, 9);
});

console.log(total + " testes de núcleo executados" + (process.exitCode ? " (COM FALHAS)" : " — OK"));

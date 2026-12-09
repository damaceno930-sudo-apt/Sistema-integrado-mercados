/* Núcleo do PDV — funções puras (sem DOM), testadas com Node em tests/js/test_nucleo.js.
   Valores em dinheiro sempre em CENTAVOS inteiros; quantidades em MILÉSIMOS (qtdMil) para evitar erro de ponto flutuante. */
(function (raiz, fabrica) {
  if (typeof module === "object" && module.exports) { module.exports = fabrica(); }
  else { raiz.Nucleo = fabrica(); }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // Layout da etiqueta de balança (13 dígitos): 2 + CÓDIGO(6) + VALOR EM CENTAVOS(5) + DV(1).
  // O manual não define as posições; ajuste aqui se a sua balança imprimir de outro jeito.
  const LAYOUT_BALANCA = { prefixo: "2", tamanho: 13, codigoInicio: 1, codigoTam: 6, valorInicio: 7, valorTam: 5 };

  function somenteDigitos(t) { return String(t == null ? "" : t).replace(/\D+/g, ""); }

  function dvEan13Valido(codigo) {
    if (!/^\d{13}$/.test(codigo)) return false;
    let soma = 0;
    for (let i = 0; i < 12; i++) soma += Number(codigo[i]) * (i % 2 === 0 ? 1 : 3);
    return ((10 - (soma % 10)) % 10) === Number(codigo[12]);
  }

  function validarCpf(cpf) {
    const d = somenteDigitos(cpf);
    if (d.length !== 11 || /^(\d)\1{10}$/.test(d)) return false;
    for (const t of [9, 10]) {
      let soma = 0;
      for (let i = 0; i < t; i++) soma += Number(d[i]) * (t + 1 - i);
      const dv = ((soma * 10) % 11) % 10;
      if (dv !== Number(d[t])) return false;
    }
    return true;
  }

  function formatarCpf(cpf) {
    const d = somenteDigitos(cpf);
    return d.length === 11 ? `${d.slice(0, 3)}.${d.slice(3, 6)}.${d.slice(6, 9)}-${d.slice(9)}` : d;
  }

  // "3", "0,5", "1.250" (ponto decimal) -> número; inválido -> null. Aceita de 0,001 a 9999.
  function parseQuantidade(txt) {
    const t = String(txt == null ? "" : txt).trim().replace(",", ".");
    if (!/^\d{1,4}(\.\d{1,3})?$/.test(t)) return null;
    const n = Number(t);
    return n > 0 && n <= 9999 ? n : null;
  }

  // "50", "50,5", "1.234,56" -> centavos; inválido -> null
  function parseValorBR(txt) {
    let t = String(txt == null ? "" : txt).trim().replace(/^R\$\s*/i, "");
    if (!t) return null;
    if (t.includes(",")) t = t.replace(/\./g, "").replace(",", ".");
    if (!/^\d+(\.\d{1,2})?$/.test(t)) return null;
    return Math.round(Number(t) * 100);
  }

  function formatarBRL(cent) {
    const neg = cent < 0;
    const abs = Math.abs(Math.round(cent));
    const inteiro = String(Math.floor(abs / 100)).replace(/\B(?=(\d{3})+(?!\d))/g, ".");
    return `${neg ? "-" : ""}R$ ${inteiro},${String(abs % 100).padStart(2, "0")}`;
  }

  function formatarQtd(qtdMil, unidade) {
    const u = String(unidade || "UN").toUpperCase();
    if (u === "KG") return `${(qtdMil / 1000).toFixed(3).replace(".", ",")} kg`;
    if (qtdMil % 1000 === 0) return String(qtdMil / 1000);
    return (qtdMil / 1000).toFixed(3).replace(/0+$/, "").replace(".", ",");
  }

  function subtotalCent(precoCent, qtdMil) { return Math.round((precoCent * qtdMil) / 1000); }

  // Etiqueta de balança -> { codigoProduto, valorCent } ou null se não for etiqueta de balança.
  function lerEtiquetaBalanca(codigo, layout) {
    const L = layout || LAYOUT_BALANCA;
    if (!/^\d+$/.test(codigo) || codigo.length !== L.tamanho || !codigo.startsWith(L.prefixo)) return null;
    const cod = codigo.slice(L.codigoInicio, L.codigoInicio + L.codigoTam);
    const valor = codigo.slice(L.valorInicio, L.valorInicio + L.valorTam);
    return { codigoProduto: cod, valorCent: Number(valor) };
  }

  // Peso em milésimos de kg a partir do valor total da etiqueta e do preço por kg (ambos em centavos).
  function pesoDaEtiqueta(valorCent, precoKgCent) {
    if (!(precoKgCent > 0)) return 0;
    return Math.round((valorCent * 1000) / precoKgCent);
  }

  /* Interpreta o que foi digitado/bipado no campo do leitor.
     "7891000100103"        -> { tipo:"codigo", codigo, qtd:null }
     "3*7891000100103"      -> { tipo:"codigo", codigo, qtd:3 }
     etiqueta de balança     -> { tipo:"codigo", codigo, balanca:{codigoProduto,valorCent} }
     inválido                -> { tipo:"erro", mensagem } */
  function interpretarEntrada(texto, layout) {
    const bruto = String(texto == null ? "" : texto).trim();
    if (!bruto) return { tipo: "vazio" };
    let qtd = null;
    let codigo = bruto;
    const m = bruto.match(/^(\S+?)\s*\*\s*(\S+)$/);
    if (m) {
      qtd = parseQuantidade(m[1]);
      if (qtd === null) return { tipo: "erro", mensagem: "Quantidade inválida. Use de 0,001 a 9999." };
      codigo = m[2];
    }
    if (codigo.length > 128 || /[\u0000-\u001F\u007F]/.test(codigo)) {
      return { tipo: "erro", mensagem: "Código inválido ou maior que 128 caracteres." };
    }
    const balanca = lerEtiquetaBalanca(codigo, layout);
    if (balanca && qtd !== null) return { tipo: "erro", mensagem: "Etiqueta de balança não aceita multiplicador." };
    return { tipo: "codigo", codigo, qtd, balanca };
  }

  /* ----- Venda (carrinho) ----- */
  function novaVenda() { return { itens: [], cpf: null, contador: 0, ultimo: null }; }

  function adicionarItem(venda, produto, qtdMil) {
    const precoCent = Math.round(Number(produto.preco_venda) * 100);
    venda.contador += 1;
    const item = {
      n: venda.contador, produtoId: produto.id, codigo: produto.ean_gtin || produto.codigo_interno,
      descricao: produto.descricao, unidade: produto.unidade || "UN",
      qtdMil: qtdMil, precoCent: precoCent, subCent: subtotalCent(precoCent, qtdMil), cancelado: false,
    };
    venda.itens.push(item);
    venda.ultimo = item.n;
    return item;
  }

  function cancelarItem(venda, n) {
    const item = venda.itens.find((i) => i.n === n && !i.cancelado);
    if (!item) return null;
    item.cancelado = true;
    if (venda.ultimo === n) {
      const ativos = venda.itens.filter((i) => !i.cancelado);
      venda.ultimo = ativos.length ? ativos[ativos.length - 1].n : null;
    }
    return item;
  }

  function itensAtivos(venda) { return venda.itens.filter((i) => !i.cancelado); }
  function volumes(venda) { return itensAtivos(venda).length; }
  function totalCent(venda) { return itensAtivos(venda).reduce((s, i) => s + i.subCent, 0); }
  function trocoCent(total, recebido) { return Math.max(0, recebido - total); }

  function montarPayload(venda, contexto) {
    return {
      uuid_local: contexto.uuid,
      terminal_id: contexto.terminalId,
      sessao_caixa_id: contexto.sessaoCaixaId,
      cpf_consumidor: venda.cpf,
      itens: itensAtivos(venda).map((i) => ({
        produto_id: i.produtoId, codigo: i.codigo, descricao: i.descricao,
        quantidade: i.qtdMil / 1000, preco_unitario: i.precoCent / 100,
      })),
      pagamentos: contexto.pagamentos.map((p) => ({ forma_pagamento: p.forma, valor: p.valorCent / 100 })),
      total: totalCent(venda) / 100,
      valor_recebido_dinheiro: contexto.recebidoCent / 100,
      troco: contexto.trocoCent / 100,
    };
  }

  return {
    LAYOUT_BALANCA, somenteDigitos, dvEan13Valido, validarCpf, formatarCpf, parseQuantidade, parseValorBR,
    formatarBRL, formatarQtd, subtotalCent, lerEtiquetaBalanca, pesoDaEtiqueta, interpretarEntrada,
    novaVenda, adicionarItem, cancelarItem, itensAtivos, volumes, totalCent, trocoCent, montarPayload,
  };
});

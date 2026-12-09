/* PDV Frente de Loja — interface. A lógica de cálculo e leitura de códigos está em nucleo.js (testada em Node). */
(function () {
  "use strict";
  const N = window.Nucleo, C = window.Comum, { el, limpar } = window.Comum;
  const modo = document.body.dataset.modo;            // "servidor" (navegador no servidor) ou "terminal" (cliente PDV)
  const terminalId = document.body.dataset.terminal || "CAIXA-01";
  const $ = (id) => document.getElementById(id);

  let venda = N.novaVenda();
  let multPendente = null;       // quantidade do próximo item (F3 ou "3*código")
  let ocupado = false;
  let audio = null;
  let sessaoCaixa = null;
  let ultimaSessaoFechada = null;

  const leitor = $("leitor");

  /* ---------- Som ---------- */
  function bip(freq, ms) {
    try {
      audio = audio || new (window.AudioContext || window.webkitAudioContext)();
      if (audio.state === "suspended") audio.resume();
      const osc = audio.createOscillator();
      const ganho = audio.createGain();
      osc.frequency.value = freq;
      osc.type = "square";
      ganho.gain.value = 0.05;
      osc.connect(ganho);
      ganho.connect(audio.destination);
      osc.start();
      osc.stop(audio.currentTime + ms / 1000);
    } catch (e) { /* sem áudio: segue sem som */ }
  }
  const bipOk = () => bip(1800, 90);
  const bipErro = () => bip(260, 260);

  /* ---------- Mensagens ---------- */
  let timerMsg = null;
  function aviso(texto, tipo) {
    const m = $("aviso-texto");
    m.className = tipo === "erro" ? "msg-erro" : tipo === "ok" ? "msg-ok" : "msg-aviso";
    m.textContent = texto || "";
    clearTimeout(timerMsg);
    if (texto && tipo !== "erro") timerMsg = setTimeout(() => { m.textContent = ""; }, 6000);
  }
  function erro(texto) { bipErro(); aviso(texto, "erro"); }

  /* ---------- Tela ---------- */
  function desenhar() {
    const corpo = $("cupom-corpo");
    limpar(corpo);
    if (!venda.itens.length) {
      corpo.appendChild(el("tr", {}, [el("td", { colspan: "5", classe: "vazio", texto: "Caixa livre — bipe o primeiro produto." })]));
    }
    for (const i of venda.itens) {
      const ultimo = i.n === venda.ultimo && !i.cancelado;
      const desc = i.descricao + (ultimo ? "  (último bipado)" : "") + (i.cancelado ? "  (cancelado)" : "");
      corpo.appendChild(el("tr", { classe: (ultimo ? "ultimo " : "") + (i.cancelado ? "cancelado" : "") }, [
        el("td", { classe: "num", texto: String(i.n).padStart(3, "0") }),
        el("td", { classe: "cod", texto: i.codigo }),
        el("td", { texto: desc }),
        el("td", { classe: "num", texto: N.formatarQtd(i.qtdMil, i.unidade) + " × " + N.formatarBRL(i.precoCent) }),
        el("td", { classe: "num", texto: N.formatarBRL(i.subCent) }),
      ]));
    }
    const area = $("cupom");
    area.scrollTop = area.scrollHeight;
    $("total-valor").textContent = N.formatarBRL(N.totalCent(venda));
    $("volumes").textContent = String(N.volumes(venda)).padStart(2, "0") + (N.volumes(venda) === 1 ? " item" : " itens");
    $("cpf-info").textContent = venda.cpf ? "CPF " + N.formatarCpf(venda.cpf) + " — F5" : "CPF não informado — F5";
    $("estado-venda").textContent = venda.itens.length ? "VENDA EM ANDAMENTO" : "CAIXA LIVRE";
    const selo = $("selo-mult");
    selo.hidden = multPendente === null;
    selo.textContent = multPendente === null ? "" : "× " + String(multPendente).replace(".", ",");
  }

  function focarLeitor() {
    if (!document.querySelector("dialog[open]") && sessaoCaixa) leitor.focus();
  }

  /* ---------- Chamadas à API (com novo login se a sessão vencer, sem perder a venda) ---------- */
  async function chamar(url, opcoes) {
    let r = await C.api(url, Object.assign({ redirecionar401: false }, opcoes));
    if (r.status === 401 && modo === "servidor") {
      const entrou = await pedirLogin();
      if (entrou) r = await C.api(url, Object.assign({ redirecionar401: false }, opcoes));
    }
    return r;
  }

  function pedirLogin() {
    return new Promise((resolver) => {
      const d = $("dlg-login");
      const f = $("form-relogin");
      const m = $("relogin-msg");
      m.textContent = "";
      let resolvido = false;
      const fim = (ok) => { if (!resolvido) { resolvido = true; resolver(ok); } };
      f.onsubmit = async (ev) => {
        ev.preventDefault();
        const r = await C.api("/api/login", { metodo: "POST", redirecionar401: false,
          json: { login: f.login.value, senha: f.senha.value, terminal_id: terminalId } });
        if (r.ok && r.dados.token) { C.salvarToken(r.dados.token); f.senha.value = ""; d.close(); fim(true); }
        else { m.textContent = r.dados.erro || "Não foi possível entrar."; f.senha.value = ""; f.senha.focus(); }
      };
      $("relogin-cancelar").onclick = () => { d.close(); fim(false); };
      d.addEventListener("close", () => fim(false), { once: true });
      d.showModal();
      f.login.focus();
    });
  }

  function mensagemDeFalha(r) {
    if (r.status === 401 && modo === "terminal") return "Terminal sem acesso ao servidor. Confira usuario_terminal e senha_terminal em config_pdv.json.";
    if (r.status === 403) return "Este usuário não tem permissão de venda (PDV_VENDA).";
    return r.dados.erro || "Falha na comunicação com o servidor.";
  }

  /* ---------- Leitura de código ---------- */
  async function consultarProduto(leitura) {
    const q = new URLSearchParams({ codigo: leitura.balanca ? leitura.balanca.codigoProduto : leitura.codigo });
    if (leitura.balanca) q.set("balanca", "1");
    return chamar("/api/produtos/consulta?" + q.toString());
  }

  async function lancar() {
    if (ocupado) return;
    if (!sessaoCaixa) { erro("Abra uma sessão de caixa antes de lançar produtos."); return; }
    const leitura = N.interpretarEntrada(leitor.value);
    leitor.value = "";
    if (leitura.tipo === "vazio") return;
    if (leitura.tipo === "erro") { erro(leitura.mensagem); return; }
    ocupado = true;
    try {
      const r = await consultarProduto(leitura);
      if (r.status === 404) {
        const dvRuim = /^\d{13}$/.test(leitura.codigo) && !leitura.balanca && !N.dvEan13Valido(leitura.codigo);
        erro(dvRuim ? "Leitura inválida (dígito verificador). Bipe novamente." : "Produto não cadastrado: " + leitura.codigo);
        return;
      }
      if (!r.ok) { erro(mensagemDeFalha(r)); return; }
      const p = r.dados;
      const precoCent = Math.round(Number(p.preco_venda) * 100);
      if (!(precoCent > 0)) { erro("Produto sem preço de venda: " + p.descricao); return; }

      let qtdMil;
      if (leitura.balanca) {
        qtdMil = N.pesoDaEtiqueta(leitura.balanca.valorCent, precoCent);
        if (qtdMil <= 0) { erro("Etiqueta de balança com valor zerado."); return; }
      } else {
        const qtd = leitura.qtd !== null ? leitura.qtd : (multPendente !== null ? multPendente : 1);
        qtdMil = Math.round(qtd * 1000);
        if (qtdMil % 1000 !== 0 && !p.permite_fracionado && String(p.unidade).toUpperCase() !== "KG") {
          erro("Este produto não permite quantidade fracionada: " + p.descricao);
          return;
        }
      }
      multPendente = null;
      N.adicionarItem(venda, p, qtdMil);
      bipOk();
      aviso("", "ok");
      desenhar();
    } finally {
      ocupado = false;
      focarLeitor();
    }
  }

  /* ---------- Janelas das teclas de função ---------- */
  function abrir(id, aoAbrir) {
    const d = $(id);
    if (d.open) return;
    d.addEventListener("close", focarLeitor, { once: true });
    d.showModal();
    if (aoAbrir) aoAbrir(d);
  }

  function f2Consulta() {
    abrir("dlg-consulta", (d) => {
      const campo = $("consulta-termo");
      const lista = $("consulta-lista");
      const msg = $("consulta-msg");
      campo.value = ""; limpar(lista); msg.textContent = "";
      campo.focus();
      campo.onkeydown = async (ev) => {
        if (ev.key !== "Enter") return;
        ev.preventDefault();
        const termo = campo.value.trim();
        if (!termo) return;
        limpar(lista); msg.textContent = "Consultando...";
        const porCodigo = /^[0-9]{3,14}$/.test(termo);
        const r = await chamar("/api/produtos/consulta?" + new URLSearchParams(porCodigo ? { codigo: termo } : { busca: termo }));
        if (r.status === 404 || (r.ok && r.dados.produtos && !r.dados.produtos.length)) { msg.textContent = "Nenhum produto encontrado."; return; }
        if (!r.ok) { msg.textContent = mensagemDeFalha(r); return; }
        msg.textContent = "";
        for (const p of (r.dados.produtos || [r.dados])) {
          lista.appendChild(el("div", { classe: "resultado" }, [
            el("div", {}, [el("strong", { texto: p.descricao }), el("div", { classe: "cod", texto: p.ean_gtin || p.codigo_interno })]),
            el("div", { classe: "preco num", texto: N.formatarBRL(Math.round(Number(p.preco_venda) * 100)) + (String(p.unidade).toUpperCase() === "KG" ? " /kg" : "") }),
            el("div", { classe: "msg-aviso", texto: "Saldo em estoque: " + String(p.estoque_atual).replace(".", ",") }),
          ]));
        }
      };
    });
  }

  function f3Multiplicar() {
    abrir("dlg-mult", () => {
      const campo = $("mult-valor");
      campo.value = multPendente !== null ? String(multPendente).replace(".", ",") : "";
      $("mult-msg").textContent = "";
      campo.focus(); campo.select();
    });
  }

  function f4CancelarItem() {
    const ativos = N.itensAtivos(venda);
    if (!ativos.length) { erro("Não há item para cancelar."); return; }
    abrir("dlg-cancelar-item", () => {
      const campo = $("cancelar-numero");
      campo.value = String(venda.ultimo || ativos[ativos.length - 1].n);
      $("cancelar-msg").textContent = "";
      campo.focus(); campo.select();
    });
  }

  function f5Cpf() {
    abrir("dlg-cpf", () => {
      const campo = $("cpf-valor");
      campo.value = venda.cpf ? N.formatarCpf(venda.cpf) : "";
      $("cpf-msg").textContent = "";
      campo.focus(); campo.select();
    });
  }

  function f8CancelarVenda() {
    if (!venda.itens.length) { erro("Não há venda em andamento."); return; }
    abrir("dlg-cancelar-venda");
  }

  let pagamentoAberto = null;
  function f10Pagamento() {
    if (!sessaoCaixa) { erro("Abra uma sessão de caixa antes de receber o pagamento."); return; }
    if (!N.volumes(venda)) { erro("Nenhum item na venda."); return; }
    abrir("dlg-pagamento", () => {
      const total = N.totalCent(venda);
      $("pg-total").textContent = N.formatarBRL(total);
      $("pg-recebido").value = "";
      $("pg-troco").textContent = N.formatarBRL(0);
      $("pg-msg").textContent = "";
      $("pg-confirmar").disabled = false;
      pagamentoAberto = total;
      $("pg-recebido").focus();
    });
  }

  function recebidoAtual() {
    const bruto = $("pg-recebido").value.trim();
    return bruto === "" ? pagamentoAberto : N.parseValorBR(bruto);
  }

  function uuid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    const b = new Uint8Array(16);
    crypto.getRandomValues(b);
    b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
    const h = Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
    return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
  }

  async function confirmarPagamento() {
    const total = N.totalCent(venda);
    const recebido = recebidoAtual();
    const msg = $("pg-msg");
    if (recebido === null) { msg.textContent = "Valor recebido inválido."; return; }
    if (recebido < total) { msg.textContent = "Valor recebido menor que o total."; return; }
    const troco = N.trocoCent(total, recebido);
    const recebidoCent = recebido;
    $("pg-confirmar").disabled = true;
    msg.textContent = "Enviando venda...";
    const payload = N.montarPayload(venda, {
      uuid: venda.uuid || (venda.uuid = uuid()), terminalId: terminalId, sessaoCaixaId: sessaoCaixa && sessaoCaixa.id, trocoCent: troco, recebidoCent: recebidoCent,
      pagamentos: [{ forma: "DINHEIRO", valorCent: total }],
    });
    const r = await chamar("/api/pdv/finalizar", { metodo: "POST", json: payload });
    $("pg-confirmar").disabled = false;

    if (r.status === 201 || r.status === 200) {
      $("dlg-pagamento").close();
      const numero = r.dados.venda_id ? " nº " + r.dados.venda_id : "";
      if (r.dados.venda_id) {
        const botaoRecibo = $("btn-imprimir-recibo");
        botaoRecibo.dataset.vendaId = String(r.dados.venda_id);
        botaoRecibo.hidden = false;
      }
      venda = N.novaVenda(); multPendente = null; desenhar();
      const estadoGaveta = r.dados.gaveta && r.dados.gaveta.estado;
      const infoGaveta = estadoGaveta === "COMANDO_ENVIADO"
        ? " Comando da gaveta enviado (abertura física não confirmada)."
        : ["RESULTADO_DESCONHECIDO", "PARCIAL"].includes(estadoGaveta)
          ? " Atenção: resultado do comando da gaveta incerto; verifique fisicamente e não reenvie automaticamente." : "";
      aviso("Venda" + numero + " registrada. Troco: " + N.formatarBRL(troco) + infoGaveta, "ok");
      bipOk();
      await atualizarSessao();
    } else if (r.status === 202) {
      $("dlg-pagamento").close();
      venda = N.novaVenda(); multPendente = null; desenhar();
      const estadoGaveta = r.dados.gaveta && r.dados.gaveta.estado;
      const infoGaveta = estadoGaveta === "COMANDO_ENVIADO"
        ? " Comando da gaveta enviado (abertura física não confirmada)."
        : ["RESULTADO_DESCONHECIDO", "PARCIAL"].includes(estadoGaveta)
          ? " Atenção: resultado do comando da gaveta incerto; verifique fisicamente e não reenvie automaticamente." : "";
      aviso("Servidor sem resposta: venda guardada na fila deste terminal e será enviada quando ele voltar. Troco: " + N.formatarBRL(troco) + infoGaveta, "aviso");
    } else if (r.status === 404 && modo === "servidor") {
      msg.textContent = "O servidor ainda não aceita finalizar vendas. A venda NÃO foi registrada.";
    } else {
      msg.textContent = mensagemDeFalha(r);
    }
  }

  function aplicarEstadoSessao(sessao, offline) {
    sessaoCaixa = sessao ? {
      id: Number(sessao.sessao_caixa_id || sessao.id),
      totaisEsperados: sessao.totais_esperados || {},
      offline: Boolean(offline || sessao.offline),
    } : null;
    const aberta = Boolean(sessaoCaixa && Number.isInteger(sessaoCaixa.id) && sessaoCaixa.id > 0);
    $("estado-caixa").textContent = aberta
      ? `SESSÃO ${sessaoCaixa.id} ABERTA${sessaoCaixa.offline ? " · OFFLINE" : ""}`
      : "CAIXA FECHADO — abra uma sessão";
    $("btn-abrir-caixa").hidden = aberta;
    $("btn-fechar-caixa").hidden = !aberta;
    $("btn-fechar-caixa").disabled = !aberta || sessaoCaixa.offline || venda.itens.length > 0;
    leitor.disabled = !aberta;
    $("btn-lancar").disabled = !aberta;
    if (aberta) focarLeitor();
  }

  async function atualizarSessao() {
    const r = await chamar("/api/caixa/sessoes/atual?" + new URLSearchParams({ terminal_id: terminalId }));
    if (!r.ok) {
      aplicarEstadoSessao(null, false);
      if (r.status !== 503) $("estado-caixa").textContent = r.dados.erro || "Não foi possível consultar o caixa.";
      return;
    }
    aplicarEstadoSessao(r.dados.sessao || null, Boolean(r.dados.offline));
  }

  function abrirCaixa() {
    abrir("dlg-abrir-caixa", () => {
      $("valor-abertura").value = "0,00";
      $("abrir-caixa-msg").textContent = "";
      $("valor-abertura").focus();
    });
  }

  function iniciarFechamento() {
    if (!sessaoCaixa || sessaoCaixa.offline) { erro("O fechamento exige sessão online no servidor central."); return; }
    if (venda.itens.length) { erro("Finalize ou cancele a venda em andamento antes de fechar o caixa."); return; }
    const e = sessaoCaixa.totaisEsperados || {};
    const nomes = { DINHEIRO: "Dinheiro", PIX: "PIX", DEBITO: "Débito", CREDITO: "Crédito", VOUCHER: "Voucher" };
    $("fechamento-resumo").textContent = "Valores esperados: " + Object.keys(nomes)
      .map((f) => `${nomes[f]} ${N.formatarBRL(Math.round(Number(e[f] || 0) * 100))}`).join(" · ");
    $("contagem-dinheiro").value = "";
    $("contagem-pix").value = "0,00";
    $("contagem-debito").value = "0,00";
    $("contagem-credito").value = "0,00";
    $("contagem-voucher").value = "0,00";
    $("justificativa-caixa").value = "";
    $("pin-caixa").value = "";
    $("fechar-caixa-msg").textContent = "";
    abrir("dlg-fechar-caixa", () => $("contagem-dinheiro").focus());
  }

  $("btn-abrir-caixa").addEventListener("click", abrirCaixa);
  $("btn-fechar-caixa").addEventListener("click", iniciarFechamento);
  $("form-abrir-caixa").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const centavos = N.parseValorBR($("valor-abertura").value);
    if (centavos === null) { $("abrir-caixa-msg").textContent = "Valor inicial inválido."; return; }
    const r = await chamar("/api/caixa/sessoes/abrir", {
      metodo: "POST", json: { terminal_id: terminalId, valor_abertura: centavos / 100 },
    });
    if (!r.ok) { $("abrir-caixa-msg").textContent = r.dados.erro || "Não foi possível abrir a sessão."; return; }
    $("dlg-abrir-caixa").close();
    await atualizarSessao();
    aviso("Sessão de caixa aberta.", "ok");
  });
  $("form-fechar-caixa").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!sessaoCaixa || sessaoCaixa.offline) { $("fechar-caixa-msg").textContent = "Sessão indisponível para fechamento."; return; }
    const campos = { DINHEIRO: "contagem-dinheiro", PIX: "contagem-pix", DEBITO: "contagem-debito", CREDITO: "contagem-credito", VOUCHER: "contagem-voucher" };
    const contagens = {};
    for (const [forma, id] of Object.entries(campos)) {
      const centavos = N.parseValorBR($(id).value);
      if (centavos === null || centavos < 0) { $("fechar-caixa-msg").textContent = `Contagem inválida para ${forma}.`; return; }
      contagens[forma] = centavos / 100;
    }
    const r = await chamar(`/api/caixa/sessoes/${sessaoCaixa.id}/fechar`, {
      metodo: "POST", json: { contagens, justificativa: $("justificativa-caixa").value,
        pin_gerente: $("pin-caixa").value },
    });
    if (!r.ok) { $("fechar-caixa-msg").textContent = r.dados.erro || "Não foi possível fechar a sessão."; return; }
    ultimaSessaoFechada = sessaoCaixa.id;
    $("btn-imprimir-fechamento").hidden = false;
    $("dlg-fechar-caixa").close();
    aplicarEstadoSessao(null, false);
    aviso("Sessão fechada e apurada.", "ok");
  });

  /* ---------- Eventos ---------- */
  $("btn-lancar").addEventListener("click", lancar);
  leitor.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); lancar(); } });
  leitor.addEventListener("blur", () => setTimeout(focarLeitor, 0));

  const teclas = { F2: f2Consulta, F3: f3Multiplicar, F4: f4CancelarItem, F5: f5Cpf, F8: f8CancelarVenda, F10: f10Pagamento };
  document.addEventListener("keydown", (ev) => {
    if (!(ev.key in teclas)) return;
    ev.preventDefault();                       // F5 não pode recarregar a página no meio da venda
    if (document.querySelector("dialog[open]")) return;
    teclas[ev.key]();
  });
  for (const b of document.querySelectorAll("[data-tecla]")) {
    b.addEventListener("click", () => { if (!document.querySelector("dialog[open]")) teclas[b.dataset.tecla](); });
  }

  // F3
  $("form-mult").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const bruto = $("mult-valor").value.trim();
    if (bruto === "") { multPendente = null; $("dlg-mult").close(); desenhar(); return; }
    const q = N.parseQuantidade(bruto);
    if (q === null) { $("mult-msg").textContent = "Quantidade inválida (0,001 a 9999)."; return; }
    multPendente = q; $("dlg-mult").close(); desenhar();
  });
  // F4
  $("form-cancelar-item").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const n = Number($("cancelar-numero").value);
    const item = N.cancelarItem(venda, n);
    if (!item) { $("cancelar-msg").textContent = "Item inexistente ou já cancelado."; return; }
    $("dlg-cancelar-item").close(); desenhar(); aviso("Item " + String(n).padStart(3, "0") + " cancelado.", "aviso");
  });
  // F5
  $("form-cpf").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const bruto = $("cpf-valor").value.trim();
    if (bruto === "") { venda.cpf = null; $("dlg-cpf").close(); desenhar(); return; }
    if (!N.validarCpf(bruto)) { $("cpf-msg").textContent = "CPF inválido."; return; }
    venda.cpf = N.somenteDigitos(bruto); $("dlg-cpf").close(); desenhar();
  });
  // F8
  $("form-cancelar-venda").addEventListener("submit", (ev) => {
    ev.preventDefault();
    venda = N.novaVenda(); multPendente = null;
    $("dlg-cancelar-venda").close(); desenhar(); aviso("Venda cancelada.", "aviso");
  });
  // F10
  $("form-pagamento").addEventListener("submit", (ev) => { ev.preventDefault(); confirmarPagamento(); });
  $("btn-imprimir-recibo").addEventListener("click", async () => {
    const vendaId = $("btn-imprimir-recibo").dataset.vendaId;
    if (!vendaId) return;
    const janela = window.open("about:blank", "_blank");
    if (!janela) { erro("Permita a abertura da janela para imprimir o recibo."); return; }
    janela.document.write("<p>Carregando recibo...</p>");
    try {
      const resposta = await fetch(`/api/pdv/vendas/${encodeURIComponent(vendaId)}/recibo/imprimir`, {
        headers: { Authorization: "Bearer " + (C.token() || ""), Accept: "text/html" },
      });
      if (!resposta.ok) throw new Error("Não foi possível recuperar o recibo (HTTP " + resposta.status + ").");
      janela.document.open();
      janela.document.write(await resposta.text());
      janela.document.close();
    } catch (e) {
      janela.close();
      erro(e.message || "Falha ao abrir o recibo.");
    }
  });
  $("btn-imprimir-fechamento").addEventListener("click", async () => {
    if (!ultimaSessaoFechada) return;
    const janela = window.open("about:blank", "_blank");
    if (!janela) { erro("Permita a abertura da janela para imprimir o relatório."); return; }
    janela.document.write("<p>Carregando relatório...</p>");
    try {
      const resposta = await fetch(`/api/caixa/sessoes/${encodeURIComponent(ultimaSessaoFechada)}/relatorio/imprimir`, {
        headers: { Authorization: "Bearer " + (C.token() || ""), Accept: "text/html" },
      });
      if (!resposta.ok) throw new Error("Não foi possível recuperar o relatório (HTTP " + resposta.status + ").");
      janela.document.open();
      janela.document.write(await resposta.text());
      janela.document.close();
    } catch (e) {
      janela.close();
      erro(e.message || "Falha ao abrir o relatório.");
    }
  });
  $("pg-recebido").addEventListener("input", () => {
    const r = recebidoAtual();
    $("pg-troco").textContent = r === null ? "—" : N.formatarBRL(N.trocoCent(pagamentoAberto, r));
  });
  for (const b of document.querySelectorAll("[data-fechar]")) {
    b.addEventListener("click", () => $(b.dataset.fechar).close());
  }
  $("btn-recusadas").addEventListener("click", abrirRecusadas);

  /* ---------- Conexão ---------- */
  async function verificarConexao() {
    const url = modo === "terminal" ? "/api/pdv/status" : "/api/status";
    const r = await C.api(url, { redirecionar401: false });
    const online = r.ok && (modo === "terminal" ? r.dados.servidor_online === true : true);
    $("ponto-servidor").className = "ponto-online" + (online ? " on" : "");
    $("texto-servidor").textContent = online ? "SERVIDOR ONLINE" : "SERVIDOR OFFLINE";
  }

  async function verificarFila() {
    const indicador = $("estado-fila");
    if (modo !== "terminal") { indicador.hidden = true; return; }
    indicador.hidden = false;
    const atualizar = (estado, texto) => {
      if (indicador.dataset.estado !== estado) indicador.dataset.estado = estado;
      if (indicador.textContent !== texto) indicador.textContent = texto;
    };
    const r = await C.api("/api/pdv/fila", { redirecionar401: false });
    const pendentes = r.dados && r.dados.pendentes_fila;
    const rejeitadas = r.dados && r.dados.rejeitadas;
    if (!r.ok || !Number.isSafeInteger(pendentes) || !Number.isSafeInteger(rejeitadas)) {
      atualizar("atencao", "FILA INDISPONÍVEL");
    } else if (rejeitadas > 0) {
      atualizar("erro", `REVISAR RECUSADAS: ${rejeitadas} · PENDENTES: ${pendentes}`);
    } else if (pendentes > 0) {
      atualizar("atencao", `VENDAS PENDENTES: ${pendentes}`);
    } else {
      atualizar("ok", "FILA SINCRONIZADA");
    }
    const botaoRecusadas = $("btn-recusadas");
    botaoRecusadas.hidden = !r.ok || !Number.isSafeInteger(rejeitadas) || rejeitadas === 0;
    if (r.ok && rejeitadas > 0) botaoRecusadas.textContent = `VER RECUSAS (${rejeitadas})`;
  }

  async function abrirRecusadas() {
    const dialogo = $("dlg-fila-recusadas");
    const lista = $("lista-recusadas");
    limpar(lista);
    lista.appendChild(el("li", { texto: "Carregando recusas..." }));
    dialogo.showModal();
    const r = await C.api("/api/pdv/fila/recusadas", { redirecionar401: false });
    limpar(lista);
    if (!r.ok || !r.dados || !Array.isArray(r.dados.recusadas)) {
      lista.appendChild(el("li", { texto: "Não foi possível carregar as recusas. Tente novamente." }));
      return;
    }
    if (r.dados.recusadas.length === 0) {
      lista.appendChild(el("li", { texto: "Não há vendas recusadas para revisar." }));
      return;
    }
    for (const item of r.dados.recusadas) {
      const linha = el("li", { classe: "item-recusada" });
      linha.appendChild(el("strong", { texto: `Venda local ${String(item.uuid_local || "").slice(0, 8)}` }));
      linha.appendChild(el("p", { texto: String(item.motivo || "Motivo não informado.") }));
      linha.appendChild(el("small", { texto: `Recusada em ${String(item.rejeitado_em || "horário desconhecido")}` }));
      lista.appendChild(linha);
    }
  }
  setInterval(verificarConexao, 10000);
  setInterval(verificarFila, 5000);
  setInterval(atualizarSessao, 30000);

  if (modo === "servidor" && !C.token()) { C.irParaLogin(); return; }
  desenhar();
  verificarConexao();
  verificarFila();
  atualizarSessao();
})();

(function () {
  "use strict";
  const C = window.Comum, N = window.Nucleo, { el, limpar } = window.Comum;
  if (!C.token()) { C.irParaLogin(); return; }

  const $ = (id) => document.getElementById(id);

  function definirStatus(online, versao) {
    const ponto = $("ponto-servidor");
    ponto.className = "ponto-online" + (online ? " on" : "");
    $("texto-servidor").textContent = online ? "Servidor LAN: online" : "Servidor LAN: sem resposta";
    if (versao) $("versao").textContent = "Sistema Integrado Mercados v" + versao;
  }

  async function carregarUsuario() {
    const r = await C.api("/api/eu");
    if (r.ok) {
      $("usuario-nome").textContent = r.dados.nome + " • " + r.dados.perfil;
      if (r.dados.permissoes && r.dados.permissoes.PDV_VENDAS_CONCILIAR) {
        $("nav-conciliacao").hidden = false;
        $("sec-conciliacao").hidden = false;
        carregarRecusas();
      }
    }
  }

  function preencherEstoque(lista, total) {
    const corpo = $("estoque-corpo");
    limpar(corpo);
    if (!lista.length) {
      corpo.appendChild(el("tr", {}, [el("td", { colspan: "3", classe: "tabela-vazia", texto: "Nenhum produto abaixo do estoque mínimo." })]));
    }
    for (const p of lista) {
      const unid = p.unidade === "KG" ? " kg" : " un";
      corpo.appendChild(el("tr", {}, [
        el("td", { classe: "cod", texto: p.ean || p.codigo }),
        el("td", { texto: p.descricao }),
        el("td", {}, [el("span", { classe: "selo selo-alerta", texto: "Reposição necessária" }),
                      el("span", { classe: "num", texto: " (" + String(p.saldo).replace(".", ",") + unid + ")" })]),
      ]));
    }
    $("estoque-total").textContent = total > lista.length ? "Mostrando " + lista.length + " de " + total + " produtos em situação crítica." : "";
  }

  async function carregarPainel() {
    const r = await C.api("/api/painel/resumo");
    if (r.status === 403) {
      $("painel-aviso").textContent = "Seu perfil não tem acesso aos indicadores gerenciais.";
      return;
    }
    if (!r.ok) { $("painel-aviso").textContent = r.dados.erro || "Não foi possível carregar os indicadores."; return; }
    $("kpi-vendas").textContent = N.formatarBRL(r.dados.vendas_dia_cent);
    $("kpi-cupons").textContent = String(r.dados.cupons_emitidos);
    $("kpi-ticket").textContent = N.formatarBRL(r.dados.ticket_medio_cent);
    preencherEstoque(r.dados.estoque_critico, r.dados.total_estoque_critico);
  }

  let recusaAtualId = null;
  function rotuloStatus(status) {
    return ({ ABERTA: "Aberta", CONCILIADA: "Conciliada", RESOLVIDA_SEM_REENVIO: "Encerrada sem reenvio" })[status] || status;
  }

  async function carregarRecusas() {
    const filtro = encodeURIComponent($("recusas-filtro").value);
    const r = await C.api("/api/pdv/recusas?status=" + filtro + "&limite=100");
    const corpo = $("recusas-corpo");
    limpar(corpo);
    if (!r.ok) {
      corpo.appendChild(el("tr", {}, [el("td", { colspan: "6", classe: "tabela-vazia", texto: r.dados.erro || "Não foi possível carregar as recusas." })]));
      $("recusas-aviso").textContent = "A consulta das recusas falhou.";
      $("recusas-aviso").className = "msg msg-erro";
      return;
    }
    $("recusas-aviso").textContent = "Payloads originais preservados; toda alteração e tentativa de reenvio fica registrada no histórico.";
    $("recusas-aviso").className = "msg msg-aviso";
    if (!r.dados.itens.length) {
      corpo.appendChild(el("tr", {}, [el("td", { colspan: "6", classe: "tabela-vazia", texto: "Nenhuma recusa nesta situação." })]));
    }
    for (const item of r.dados.itens) {
      const abrir = el("button", { type: "button", classe: "btn btn-contorno", texto: "Detalhes" });
      abrir.addEventListener("click", () => abrirRecusa(item.id));
      corpo.appendChild(el("tr", {}, [
        el("td", { texto: item.criada_em || "—" }),
        el("td", { classe: "cod", texto: item.terminal_id || "—" }),
        el("td", { classe: "cod", texto: item.uuid_local || "—" }),
        el("td", { texto: item.motivo_ultima_tentativa || item.motivo_original || "—" }),
        el("td", { texto: rotuloStatus(item.status) }),
        el("td", {}, [abrir]),
      ]));
    }
    $("recusas-total").textContent = "Exibindo " + r.dados.itens.length + " de " + r.dados.total + " registro(s).";
  }

  async function abrirRecusa(id) {
    const r = await C.api("/api/pdv/recusas/" + encodeURIComponent(id));
    if (!r.ok) {
      $("recusas-aviso").textContent = r.dados.erro || "Não foi possível abrir o detalhe.";
      $("recusas-aviso").className = "msg msg-erro";
      return;
    }
    const d = r.dados;
    recusaAtualId = d.id;
    $("recusa-resumo").textContent = "Recusa #" + d.id + " • " + rotuloStatus(d.status) + " • operador #" + (d.operador_id || "removido") + " • terminal " + d.terminal_id + " • UUID " + d.uuid_local + (d.venda_id ? " • venda vinculada #" + d.venda_id : "");
    $("recusa-motivo").textContent = "Motivo original (HTTP " + d.codigo_http_original + "): " + d.motivo_original + (d.motivo_ultima_tentativa ? " | Última tentativa: " + d.motivo_ultima_tentativa : "");
    $("recusa-original").textContent = JSON.stringify(d.payload_original, null, 2);
    $("recusa-venda-existente").hidden = !d.venda_existente;
    $("recusa-venda-json").textContent = d.venda_existente ? JSON.stringify(d.venda_existente, null, 2) : "";
    $("recusa-payload").value = JSON.stringify(d.payload_corrigido || d.payload_original, null, 2);
    $("recusa-payload").readOnly = d.status !== "ABERTA";
    $("recusa-justificativa").value = "";
    for (const idBtn of ["btn-recusa-corrigir", "btn-recusa-reprocessar", "btn-recusa-encerrar"]) $(idBtn).hidden = d.status !== "ABERTA";
    const historico = $("recusa-historico");
    limpar(historico);
    for (const c of d.correcoes || []) {
      historico.appendChild(el("li", { texto: "Correção v" + c.versao + " • " + c.criada_em + " • usuário #" + (c.usuario_id || "removido") + " • " + c.justificativa }));
    }
    for (const e of d.eventos || []) {
      const detalhe = e.detalhes && e.detalhes.motivo ? " — " + e.detalhes.motivo : "";
      historico.appendChild(el("li", { texto: e.criado_em + " • " + e.acao + " • usuário #" + (e.usuario_id || "removido") + (e.justificativa ? " • " + e.justificativa : "") + detalhe }));
    }
    $("recusa-msg").textContent = "";
    $("recusa-msg").className = "msg";
    $("dlg-recusa").showModal();
  }

  function justificativaRecusa() {
    const texto = $("recusa-justificativa").value.trim();
    if (!texto) {
      $("recusa-msg").textContent = "A justificativa é obrigatória para esta ação.";
      $("recusa-msg").className = "msg msg-erro";
      return null;
    }
    return texto;
  }

  async function salvarCorrecaoRecusa() {
    const justificativa = justificativaRecusa();
    if (!justificativa) return;
    let payload;
    try { payload = JSON.parse($("recusa-payload").value); }
    catch (e) {
      $("recusa-msg").textContent = "JSON inválido. Revise a estrutura antes de salvar.";
      $("recusa-msg").className = "msg msg-erro";
      return;
    }
    const r = await C.api("/api/pdv/recusas/" + recusaAtualId + "/correcao", { metodo: "PUT", json: { payload, justificativa } });
    const mensagem = r.ok ? "Versão de correção " + r.dados.versao_correcao + " salva; o original continua preservado." : (r.dados.erro || "Não foi possível salvar a correção.");
    if (r.ok) { await abrirRecusa(recusaAtualId); await carregarRecusas(); }
    $("recusa-msg").textContent = mensagem;
    $("recusa-msg").className = "msg " + (r.ok ? "msg-ok" : "msg-erro");
  }

  async function reprocessarRecusa() {
    const justificativa = justificativaRecusa();
    if (!justificativa) return;
    const r = await C.api("/api/pdv/recusas/" + recusaAtualId + "/reprocessar", { metodo: "POST", json: { justificativa } });
    if (r.ok) {
      const mensagem = "Venda conciliada como #" + r.dados.venda_id + (r.dados.duplicada ? " (já existia; nenhuma segunda venda foi criada)." : ".");
      await carregarRecusas();
      await abrirRecusa(recusaAtualId);
      $("recusa-msg").textContent = mensagem;
      $("recusa-msg").className = "msg msg-ok";
    } else {
      const mensagem = r.dados.divergencia_payload
        ? "Conflito de UUID: a correção não foi aplicada. Compare a venda vinculada e resolva manualmente. " + r.dados.erro
        : (r.dados.erro || "O servidor recusou o reenvio; nenhum registro de venda foi criado.");
      await abrirRecusa(recusaAtualId);
      $("recusa-msg").textContent = mensagem;
      $("recusa-msg").className = "msg msg-erro";
    }
  }

  async function encerrarRecusa() {
    const justificativa = justificativaRecusa();
    if (!justificativa) return;
    if (!window.confirm("Encerrar esta recusa sem criar uma venda? O registro e o histórico serão mantidos.")) return;
    const r = await C.api("/api/pdv/recusas/" + recusaAtualId + "/encerrar", { metodo: "POST", json: { justificativa } });
    const mensagem = r.ok ? "Recusa encerrada sem reenvio. O histórico foi preservado." : (r.dados.erro || "Não foi possível encerrar a recusa.");
    if (r.ok) { await carregarRecusas(); await abrirRecusa(recusaAtualId); }
    $("recusa-msg").textContent = mensagem;
    $("recusa-msg").className = "msg " + (r.ok ? "msg-ok" : "msg-erro");
  }

  async function sair() {
    await C.api("/api/logout", { metodo: "POST", redirecionar401: false });
    C.limparToken();
    location.assign("/login");
  }

  $("btn-sair").addEventListener("click", sair);
  $("btn-atualizar-recusas").addEventListener("click", carregarRecusas);
  $("recusas-filtro").addEventListener("change", carregarRecusas);
  $("btn-recusa-fechar").addEventListener("click", () => $("dlg-recusa").close());
  $("btn-recusa-corrigir").addEventListener("click", salvarCorrecaoRecusa);
  $("btn-recusa-reprocessar").addEventListener("click", reprocessarRecusa);
  $("btn-recusa-encerrar").addEventListener("click", encerrarRecusa);
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "F1") { ev.preventDefault(); location.assign("/pdv"); }
  });

  (async function () {
    const s = await fetch("/api/status").then((r) => r.json()).catch(() => null);
    definirStatus(!!s, s && s.versao);
    await carregarUsuario();
    await carregarPainel();
  })();
})();

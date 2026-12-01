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
    if (r.ok) $("usuario-nome").textContent = r.dados.nome + " • " + r.dados.perfil;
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

  async function sair() {
    await C.api("/api/logout", { metodo: "POST", redirecionar401: false });
    C.limparToken();
    location.assign("/login");
  }

  $("btn-sair").addEventListener("click", sair);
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

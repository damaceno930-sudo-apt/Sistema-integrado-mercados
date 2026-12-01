/* Utilitários comuns às telas: sessão (token em sessionStorage), chamadas à API e montagem segura de DOM.
   Todo texto vindo da API entra na página por textContent (nunca innerHTML). */
(function () {
  "use strict";
  const CHAVE = "si_token";

  function token() { try { return sessionStorage.getItem(CHAVE); } catch (e) { return null; } }
  function salvarToken(t) { try { sessionStorage.setItem(CHAVE, t); } catch (e) { /* navegação privada: segue sem guardar */ } }
  function limparToken() { try { sessionStorage.removeItem(CHAVE); } catch (e) { /* ignora */ } }

  // Só aceita caminhos internos (evita redirecionar para outro site depois do login).
  function caminhoSeguro(destino, padrao) {
    const d = String(destino || "");
    return /^\/[A-Za-z0-9_\-\/]*$/.test(d) && !d.startsWith("//") ? d : padrao;
  }

  function irParaLogin() {
    const atual = location.pathname + location.search;
    location.assign("/login?next=" + encodeURIComponent(caminhoSeguro(location.pathname, "/erp")));
  }

  async function api(url, opcoes) {
    const o = opcoes || {};
    const cabecalhos = { Accept: "application/json" };
    const t = token();
    if (t) cabecalhos.Authorization = "Bearer " + t;
    let corpo;
    if (o.json !== undefined) { cabecalhos["Content-Type"] = "application/json"; corpo = JSON.stringify(o.json); }
    let resp;
    try {
      resp = await fetch(url, { method: o.metodo || "GET", headers: cabecalhos, body: corpo });
    } catch (e) {
      return { ok: false, status: 0, dados: { erro: "Sem conexão com o servidor." } };
    }
    let dados = {};
    try { dados = await resp.json(); } catch (e) { dados = {}; }
    if (resp.status === 401 && o.redirecionar401 !== false && document.body.dataset.modo !== "terminal") {
      limparToken();
      irParaLogin();
    }
    return { ok: resp.ok, status: resp.status, dados: dados };
  }

  function el(tag, atributos, filhos) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(atributos || {})) {
      if (k === "texto") e.textContent = v;
      else if (k === "classe") e.className = v;
      else e.setAttribute(k, v);
    }
    for (const f of [].concat(filhos || [])) e.appendChild(typeof f === "string" ? document.createTextNode(f) : f);
    return e;
  }

  function limpar(no) { while (no.firstChild) no.removeChild(no.firstChild); }

  window.Comum = { token, salvarToken, limparToken, caminhoSeguro, irParaLogin, api, el, limpar };
})();

(function () {
  "use strict";
  const C = window.Comum;
  const form = document.getElementById("form-login");
  const msg = document.getElementById("msg");
  const botao = document.getElementById("btn-entrar");
  const destino = C.caminhoSeguro(new URLSearchParams(location.search).get("next"), "/erp");

  // Já existe sessão válida? Vai direto para o destino.
  (async function () {
    if (!C.token()) return;
    const r = await C.api("/api/eu", { redirecionar401: false });
    if (r.ok) location.replace(destino);
    else C.limparToken();
  })();

  form.addEventListener("submit", async function (ev) {
    ev.preventDefault();
    msg.className = "msg";
    msg.textContent = "";
    botao.disabled = true;
    const r = await C.api("/api/login", {
      metodo: "POST", redirecionar401: false,
      json: { login: form.login.value, senha: form.senha.value, terminal_id: "NAVEGADOR" },
    });
    botao.disabled = false;
    if (r.ok && r.dados.token) {
      C.salvarToken(r.dados.token);
      location.replace(destino);
      return;
    }
    form.senha.value = "";
    form.senha.focus();
    msg.className = "msg msg-erro";
    msg.textContent = r.dados.erro || "Não foi possível entrar.";
  });
  form.login.focus();
})();

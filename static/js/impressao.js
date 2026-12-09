document.addEventListener("click", (event) => {
  if (event.target.closest("[data-imprimir]")) window.print();
});

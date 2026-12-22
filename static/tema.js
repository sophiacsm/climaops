// Aplica o tema e a barra lateral escolhidos antes de desenhar a página
// (arquivo próprio porque a política de segurança proíbe scripts embutidos).
(function () {
  try {
    var raiz = document.documentElement;
    var tema = localStorage.getItem("climaops-tema");
    if (tema === "claro" || tema === "escuro") raiz.setAttribute("data-tema", tema);
    if (localStorage.getItem("climaops-lateral") === "recolhida") raiz.classList.add("recolhida");
  } catch (erro) { /* armazenamento indisponível: segue o padrão do sistema */ }
})();

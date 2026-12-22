// Comportamentos da interface. Fica num arquivo próprio porque a política de
// segurança (CSP) da aplicação não permite scripts embutidos no HTML.
document.addEventListener("submit", function (evento) {
  var formulario = evento.target;
  var pergunta = formulario.getAttribute("data-confirmar");
  if (pergunta && !window.confirm(pergunta)) {
    evento.preventDefault();
    return;
  }
  // Estado de carregamento: evita clique duplo e mostra que algo está acontecendo.
  var botao = evento.submitter || formulario.querySelector("button[type=submit], button:not([type])");
  if (botao && formulario.hasAttribute("data-carregando")) {
    window.setTimeout(function () {
      botao.setAttribute("aria-busy", "true");
      botao.disabled = true;
    }, 0);
  }
});

(function () {
  var raiz = document.documentElement;

  function guardar(chave, valor) {
    try { localStorage.setItem(chave, valor); } catch (erro) { /* sem armazenamento */ }
  }

  function temaAtual() {
    var escolhido = raiz.getAttribute("data-tema");
    if (escolhido) return escolhido;
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "escuro" : "claro";
  }

  function atualizarBotaoTema(botao) {
    var escuro = temaAtual() === "escuro";
    botao.setAttribute("aria-pressed", escuro ? "true" : "false");
    botao.setAttribute("title", escuro ? "Usar modo claro" : "Usar modo escuro");
    botao.setAttribute("aria-label", escuro ? "Usar modo claro" : "Usar modo escuro");
  }

  document.addEventListener("DOMContentLoaded", function () {
    var botaoTema = document.getElementById("alternar-tema");
    if (botaoTema) {
      atualizarBotaoTema(botaoTema);
      botaoTema.addEventListener("click", function () {
        var novo = temaAtual() === "escuro" ? "claro" : "escuro";
        raiz.setAttribute("data-tema", novo);
        guardar("climaops-tema", novo);
        atualizarBotaoTema(botaoTema);
        document.dispatchEvent(new CustomEvent("climaops:tema"));
      });
    }

    var botaoLateral = document.getElementById("alternar-lateral");
    if (botaoLateral) {
      var estreito = function () { return window.matchMedia("(max-width: 900px)").matches; };
      var sincronizar = function () {
        var aberta = estreito() ? raiz.classList.contains("menu-aberto") : !raiz.classList.contains("recolhida");
        botaoLateral.setAttribute("aria-expanded", aberta ? "true" : "false");
      };
      sincronizar();
      botaoLateral.addEventListener("click", function () {
        if (estreito()) {
          raiz.classList.toggle("menu-aberto");
        } else {
          raiz.classList.toggle("recolhida");
          guardar("climaops-lateral", raiz.classList.contains("recolhida") ? "recolhida" : "aberta");
          document.dispatchEvent(new CustomEvent("climaops:tema"));
        }
        sincronizar();
      });
      document.addEventListener("keydown", function (evento) {
        if (evento.key === "Escape" && raiz.classList.contains("menu-aberto")) {
          raiz.classList.remove("menu-aberto");
          sincronizar();
          botaoLateral.focus();
        }
      });
    }

    // Filtros que se aplicam ao escolher uma opção (o botão continua para quem navega sem script).
    document.querySelectorAll("select[data-auto]").forEach(function (seletor) {
      seletor.addEventListener("change", function () { seletor.form.submit(); });
    });

    // Copiar o segredo de um webhook recém-criado.
    document.querySelectorAll("[data-copiar]").forEach(function (botao) {
      botao.addEventListener("click", function () {
        var alvo = document.getElementById(botao.getAttribute("data-copiar"));
        if (alvo && navigator.clipboard) {
          navigator.clipboard.writeText(alvo.textContent.trim()).then(function () {
            botao.textContent = "Copiado";
          });
        }
      });
    });
  });
})();

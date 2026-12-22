// Gráficos interativos do ClimaOps, em SVG, sem bibliotecas externas.
// Os dados vêm de <script type="application/json"> (a CSP proíbe script embutido).
// Cada gráfico tem tooltip com o mouse, navegação pelas setas do teclado e uma
// tabela equivalente na página, para quem não enxerga o gráfico.
(function () {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";
  var ALTURA = 220;
  var MARGEM = { topo: 26, direita: 52, baixo: 28, esquerda: 40 };

  function el(nome, atributos, pai) {
    var no = document.createElementNS(NS, nome);
    Object.keys(atributos || {}).forEach(function (chave) { no.setAttribute(chave, atributos[chave]); });
    if (pai) pai.appendChild(no);
    return no;
  }

  function numero(valor, casas) {
    if (valor === null || valor === undefined || isNaN(valor)) return "—";
    return Number(valor).toFixed(casas === undefined ? 1 : casas).replace(".", ",");
  }

  function hora(texto) { return String(texto).slice(11, 16); }
  var SEMANA = ["dom", "seg", "ter", "qua", "qui", "sex", "sáb"];
  function dia(texto) {
    var partes = String(texto).slice(0, 10).split("-");
    var data = new Date(Number(partes[0]), Number(partes[1]) - 1, Number(partes[2]));
    return SEMANA[data.getDay()] + " " + partes[2] + "/" + partes[1];
  }
  function diaHora(texto) { return dia(texto) + " " + hora(texto); }

  function ticks(minimo, maximo, quantidade) {
    if (minimo === maximo) { minimo -= 1; maximo += 1; }
    var passoBruto = (maximo - minimo) / quantidade;
    var potencia = Math.pow(10, Math.floor(Math.log10(passoBruto)));
    var passo = [1, 2, 2.5, 5, 10].map(function (m) { return m * potencia; })
      .find(function (p) { return p >= passoBruto; }) || potencia * 10;
    var inicio = Math.floor(minimo / passo) * passo;
    var lista = [];
    for (var v = inicio; v <= maximo + passo * 0.5; v += passo) lista.push(Math.round(v * 1000) / 1000);
    return lista;
  }

  function base(container, rotulo) {
    container.innerHTML = "";
    var largura = Math.max(container.clientWidth, 280);
    var svg = el("svg", {
      viewBox: "0 0 " + largura + " " + ALTURA, role: "img", "aria-label": rotulo, tabindex: "0",
      focusable: "true",
    }, container);
    var dica = document.createElement("div");
    dica.className = "dica";
    dica.hidden = true;
    container.appendChild(dica);
    return { svg: svg, dica: dica, largura: largura, ploteLargura: largura - MARGEM.esquerda - MARGEM.direita,
             ploteAltura: ALTURA - MARGEM.topo - MARGEM.baixo };
  }

  function eixoY(ctx, escala, valores, unidade) {
    valores.forEach(function (v) {
      var y = escala(v);
      el("line", { x1: MARGEM.esquerda, x2: MARGEM.esquerda + ctx.ploteLargura, y1: y, y2: y, class: "grade-linha" }, ctx.svg);
      var t = el("text", { x: MARGEM.esquerda - 6, y: y + 4, "text-anchor": "end", class: "eixo-texto" }, ctx.svg);
      t.textContent = numero(v, Math.abs(v) < 10 && v % 1 ? 1 : 0);
    });
    var u = el("text", { x: MARGEM.esquerda - 6, y: 11, "text-anchor": "end", class: "eixo-texto" }, ctx.svg);
    u.textContent = unidade;
  }

  function eixoX(ctx, pontos, posicao, rotuloX) {
    var maximoRotulos = Math.max(2, Math.floor(ctx.ploteLargura / 70));
    var passo = Math.max(1, Math.ceil(pontos.length / maximoRotulos));
    pontos.forEach(function (p, i) {
      if (i % passo) return;
      var t = el("text", { x: posicao(i), y: ALTURA - 8, "text-anchor": "middle", class: "eixo-texto" }, ctx.svg);
      t.textContent = rotuloX(p);
    });
  }

  // Interação comum: posiciona o cursor no ponto mais próximo e mostra a dica.
  function interacao(ctx, pontos, posicao, conteudo, marcar) {
    var atual = -1;
    var cursor = el("line", { y1: MARGEM.topo, y2: MARGEM.topo + ctx.ploteAltura, class: "cursor", visibility: "hidden" }, ctx.svg);
    function mostrar(i) {
      if (i < 0 || i >= pontos.length) return;
      atual = i;
      var x = posicao(i);
      cursor.setAttribute("x1", x); cursor.setAttribute("x2", x); cursor.setAttribute("visibility", "visible");
      if (marcar) marcar(i);
      ctx.dica.innerHTML = conteudo(pontos[i]);
      ctx.dica.hidden = false;
      var escala = ctx.svg.getBoundingClientRect().width / ctx.largura || 1;
      var esquerda = x * escala + 12;
      if (esquerda + ctx.dica.offsetWidth > ctx.svg.getBoundingClientRect().width) esquerda = x * escala - ctx.dica.offsetWidth - 12;
      ctx.dica.style.left = Math.max(0, esquerda) + "px";
      ctx.dica.style.top = "8px";
    }
    function esconder() {
      cursor.setAttribute("visibility", "hidden");
      ctx.dica.hidden = true;
      if (marcar) marcar(-1);
    }
    var alvo = el("rect", { x: MARGEM.esquerda, y: 0, width: ctx.ploteLargura, height: ALTURA, class: "alvo" }, ctx.svg);
    alvo.addEventListener("pointermove", function (evento) {
      var caixa = ctx.svg.getBoundingClientRect();
      var x = (evento.clientX - caixa.left) * (ctx.largura / caixa.width);
      var melhor = 0, distancia = Infinity;
      pontos.forEach(function (_, i) { var d = Math.abs(posicao(i) - x); if (d < distancia) { distancia = d; melhor = i; } });
      mostrar(melhor);
    });
    alvo.addEventListener("pointerleave", esconder);
    ctx.svg.addEventListener("keydown", function (evento) {
      if (evento.key === "ArrowRight" || evento.key === "ArrowLeft") {
        evento.preventDefault();
        mostrar(Math.min(pontos.length - 1, Math.max(0, (atual < 0 ? 0 : atual) + (evento.key === "ArrowRight" ? 1 : -1))));
      } else if (evento.key === "Escape") { esconder(); }
    });
    ctx.svg.addEventListener("focus", function () { mostrar(atual < 0 ? 0 : atual); });
    ctx.svg.addEventListener("blur", esconder);
  }

  // --- Linhas (1 ou 2 séries, mesma unidade e mesmo eixo) ----------------------------
  function linhas(container, pontos, cfg) {
    var validos = pontos.filter(function (p) { return cfg.series.some(function (s) { return p[s.campo] !== null && p[s.campo] !== undefined; }); });
    if (validos.length < 2) { container.innerHTML = '<p class="grafico-vazio">Sem dados suficientes para o gráfico.</p>'; return; }
    var ctx = base(container, cfg.rotulo);
    var todos = [];
    validos.forEach(function (p) { cfg.series.forEach(function (s) { if (p[s.campo] !== null) todos.push(p[s.campo]); }); });
    var marcas = ticks(Math.min.apply(null, todos), Math.max.apply(null, todos), 4);
    var minimo = marcas[0], maximo = marcas[marcas.length - 1];
    var y = function (v) { return MARGEM.topo + ctx.ploteAltura - (v - minimo) / (maximo - minimo) * ctx.ploteAltura; };
    var x = function (i) { return MARGEM.esquerda + (validos.length === 1 ? 0 : i / (validos.length - 1) * ctx.ploteLargura); };
    eixoY(ctx, y, marcas, cfg.unidade);
    eixoX(ctx, validos, x, cfg.rotuloX);
    var marcadores = [];
    cfg.series.forEach(function (s, indice) {
      var caminho = "", area = "", primeiro = null, ultimo = null;
      validos.forEach(function (p, i) {
        if (p[s.campo] === null || p[s.campo] === undefined) return;
        var px = x(i), py = y(p[s.campo]);
        caminho += (caminho ? "L" : "M") + px.toFixed(1) + "," + py.toFixed(1);
        if (primeiro === null) primeiro = i;
        ultimo = i;
      });
      if (cfg.area && indice === 0 && primeiro !== null) {
        area = caminho + "L" + x(ultimo).toFixed(1) + "," + (MARGEM.topo + ctx.ploteAltura) + "L" + x(primeiro).toFixed(1) + "," + (MARGEM.topo + ctx.ploteAltura) + "Z";
        el("path", { d: area, class: "area-1" }, ctx.svg);
      }
      el("path", { d: caminho, class: "linha " + s.classe }, ctx.svg);
      if (ultimo !== null) {
        // Rótulo direto só no fim de cada série: identidade sem depender da cor.
        el("circle", { cx: x(ultimo), cy: y(validos[ultimo][s.campo]), r: 4, class: "marcador " + s.classe }, ctx.svg);
        var t = el("text", { x: x(ultimo) + 8, y: y(validos[ultimo][s.campo]) + 4, class: "rotulo-direto" }, ctx.svg);
        t.textContent = (cfg.series.length > 1 ? s.curto + " " : "") + numero(validos[ultimo][s.campo], 0) + cfg.unidade.replace("°C", "°");
      }
      marcadores.push(el("circle", { r: 4, class: "marcador " + s.classe, visibility: "hidden" }, ctx.svg));
    });
    interacao(ctx, validos, x, cfg.dica, function (i) {
      cfg.series.forEach(function (s, indice) {
        var m = marcadores[indice];
        if (i < 0 || validos[i][s.campo] === null || validos[i][s.campo] === undefined) { m.setAttribute("visibility", "hidden"); return; }
        m.setAttribute("cx", x(i)); m.setAttribute("cy", y(validos[i][s.campo])); m.setAttribute("visibility", "visible");
      });
    });
  }

  // --- Colunas (uma série) ------------------------------------------------------------
  function colunas(container, pontos, cfg) {
    if (!pontos.length) { container.innerHTML = '<p class="grafico-vazio">Sem dados para o gráfico.</p>'; return; }
    var ctx = base(container, cfg.rotulo);
    var valores = pontos.map(function (p) { return p[cfg.campo] || 0; });
    var maximo = Math.max.apply(null, valores.concat([cfg.minimoEscala || 1]));
    var marcas = ticks(0, maximo, 4);
    var topo = marcas[marcas.length - 1];
    var y = function (v) { return MARGEM.topo + ctx.ploteAltura - v / topo * ctx.ploteAltura; };
    var banda = ctx.ploteLargura / pontos.length;
    var largura = Math.max(2, Math.min(24, banda - 2));
    var x = function (i) { return MARGEM.esquerda + banda * i + banda / 2; };
    eixoY(ctx, y, marcas, cfg.unidade);
    eixoX(ctx, pontos, x, cfg.rotuloX);
    pontos.forEach(function (p, i) {
      var v = p[cfg.campo];
      if (!v) return;
      var altura = Math.max(1, MARGEM.topo + ctx.ploteAltura - y(v));
      var raio = Math.min(4, largura / 2, altura);
      var x0 = x(i) - largura / 2, base0 = MARGEM.topo + ctx.ploteAltura, topo0 = base0 - altura;
      // Ponta arredondada de 4 px, base reta.
      var d = "M" + x0 + "," + base0 + "V" + (topo0 + raio) + "Q" + x0 + "," + topo0 + " " + (x0 + raio) + "," + topo0 +
        "H" + (x0 + largura - raio) + "Q" + (x0 + largura) + "," + topo0 + " " + (x0 + largura) + "," + (topo0 + raio) + "V" + base0 + "Z";
      el("path", { d: d, class: "barra-1" }, ctx.svg);
    });
    if (cfg.referencia) {
      var yr = y(cfg.referencia.valor);
      if (yr >= MARGEM.topo) {
        el("line", { x1: MARGEM.esquerda, x2: MARGEM.esquerda + ctx.ploteLargura, y1: yr, y2: yr, class: "referencia" }, ctx.svg);
        var tr = el("text", { x: MARGEM.esquerda + ctx.ploteLargura + 4, y: yr + 4, class: "eixo-texto" }, ctx.svg);
        tr.textContent = cfg.referencia.nome;
      }
    }
    interacao(ctx, pontos, x, cfg.dica);
  }

  // --- Configurações por tipo de gráfico ----------------------------------------------
  var TIPOS = {
    "temperatura-horas": function (c, dados) {
      linhas(c, dados.horas, {
        rotulo: "Temperatura prevista por hora, em graus Celsius", unidade: "°C", area: true, rotuloX: function (p) { return hora(p.t); },
        series: [{ campo: "temp", classe: "serie-1", curto: "Temp." }],
        dica: function (p) {
          return "<strong>" + diaHora(p.t) + "</strong>Temperatura: " + numero(p.temp) + " °C<br>Sensação: " +
            numero(p.sensacao) + " °C<br>Chuva: " + numero(p.prob, 0) + "% de chance";
        },
      });
    },
    "chuva-horas": function (c, dados) {
      colunas(c, dados.horas, {
        rotulo: "Chuva prevista por hora, em milímetros", unidade: "mm", campo: "chuva", rotuloX: function (p) { return hora(p.t); }, minimoEscala: 2,
        dica: function (p) {
          return "<strong>" + diaHora(p.t) + "</strong>Chuva: " + numero(p.chuva) + " mm<br>Probabilidade: " +
            numero(p.prob, 0) + "%<br>Rajadas: " + numero(p.rajada, 0) + " km/h";
        },
      });
    },
    "dias-minmax": function (c, dados) {
      linhas(c, dados.dias, {
        rotulo: "Temperaturas máxima e mínima previstas por dia, em graus Celsius", unidade: "°C", rotuloX: function (p) { return dia(p.d); },
        series: [{ campo: "max", classe: "serie-2", curto: "Máx." }, { campo: "min", classe: "serie-1", curto: "Mín." }],
        dica: function (p) {
          return "<strong>" + dia(p.d) + "</strong><span class='chave serie-2'></span>Máxima: " + numero(p.max) +
            " °C<br><span class='chave serie-1'></span>Mínima: " + numero(p.min) + " °C<br>Chuva: " + numero(p.chuva) +
            " mm (" + numero(p.prob, 0) + "%)";
        },
      });
    },
    "precisao": function (c, dados) {
      colunas(c, dados, {
        rotulo: "Erro absoluto médio da temperatura máxima por antecedência, em graus Celsius", unidade: "°C",
        campo: "mae", minimoEscala: 1,
        rotuloX: function (p) { return p.antecedencia + "d"; },
        dica: function (p) {
          return "<strong>" + p.antecedencia + " dia(s) de antecedência</strong>Erro médio: " + numero(p.mae) +
            " °C<br>" + p.n + " comparação(ões)";
        },
      });
    },
    "versoes": function (c, dados) {
      linhas(c, dados, {
        rotulo: "Temperaturas previstas para o dia em cada versão da previsão", unidade: "°C",
        rotuloX: function (p) { return dia(p.t); },
        series: [{ campo: "max", classe: "serie-2", curto: "Máx." }, { campo: "min", classe: "serie-1", curto: "Mín." }],
        dica: function (p) {
          return "<strong>Emitida " + p.t.slice(0, 16).replace("T", " ") + "</strong>Antecedência: " + p.antecedencia +
            " dia(s)<br>Máxima: " + numero(p.max) + " °C<br>Mínima: " + numero(p.min) + " °C";
        },
      });
    },
  };

  function desenharTodos() {
    document.querySelectorAll("[data-grafico]").forEach(function (container) {
      var fonte = document.getElementById(container.getAttribute("data-fonte"));
      var tipo = TIPOS[container.getAttribute("data-grafico")];
      if (!fonte || !tipo) return;
      try { tipo(container, JSON.parse(fonte.textContent)); }
      catch (erro) { container.innerHTML = '<p class="grafico-vazio">Não foi possível desenhar o gráfico. Os dados estão na tabela.</p>'; }
    });
  }

  var espera;
  function redesenhar() { window.clearTimeout(espera); espera = window.setTimeout(desenharTodos, 150); }
  document.addEventListener("DOMContentLoaded", desenharTodos);
  window.addEventListener("resize", redesenhar);
  document.addEventListener("climaops:tema", redesenhar);
})();

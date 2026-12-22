# Arquitetura do ClimaOps

Documento para quem vai manter ou estender o sistema. O README explica o uso; aqui ficam as decisões
de desenho e o caminho dos dados.

## Princípios

- **Pouca infraestrutura:** Python, Flask e SQLite, sem fila externa, cache externo nem serviço pago.
  Tudo roda numa máquina comum e é agendado pelo cron ou pelo Agendador de Tarefas.
- **Uma requisição por cidade:** a previsão é da cidade e é compartilhada por todas as localidades,
  contas, eventos e assinantes dela. O custo da API cresce com o número de cidades, não de pessoas.
- **Nada inventado:** sem previsão para a data, o evento fica "aguardando previsão"; dados velhos são
  mostrados com a idade; métricas de precisão só existem com observação real.
- **Apoio, não decisão:** a classificação é interna, sempre acompanhada do aviso de que não é oficial,
  e o sistema nunca cancela atividades.
- **Módulos de regra puros:** `risco.py` não toca no banco nem na rede; recebe horas e regras e
  devolve a avaliação. Isso o torna fácil de testar e de explicar.

## Fluxo dos dados

```
                 agendador (cron / Agendador de Tarefas)
                 │                 │                       │
            --todas (3 h)    --observacoes (1/dia)   --notificacoes (15 min)
                 │                 │                       │
   monitoramento.cidades_prioritarias                boletim.enviar_devidos
                 │                 │                       │
        pipeline.processar_cidade ─┘               notificacoes.processar_fila
          │  cache JSON (60 min) ou api_clima          │  reserva (lease) → canal → conclusão
          │  consumo: cota, pausa após 429             │  canais: app, e-mail, Telegram, webhook
          ▼
   banco.salvar_resposta
     previsoes_diarias · previsoes_horarias · condicoes_atuais
     avisos_oficiais · historico_previsoes (cada versão)
     observacoes_meteorologicas (só dias encerrados obs/comb)
          │
          ├─ alertas por cidade (assinantes, cadastro original) → e-mail direto, sob trava
          └─ pipeline.monitorar_eventos
               monitoramento.avaliar_evento → risco.avaliar (puro)
               riscos_eventos (histórico) → notificacoes.risco_alterado → fila
               notificacoes.avisos_oficiais_novos → fila
```

O site (`app.py` e `web_*.py`) só lê o banco, com uma exceção: localidades novas e a consulta avulsa
chamam `pipeline.processar_cidade`, que usa o cache e as mesmas proteções de consumo.

## Módulos

| Camada | Módulos |
|---|---|
| Fontes | `api_clima.py` (Visual Crossing), `provedores.py` (catálogo e Open-Meteo opcional), `consumo.py`, `armazenamento.py` |
| Dados | `banco.py`, `migracoes.py`, `backup.py`, `retencao.py` |
| Domínio | `contas.py`, `localidades.py`, `eventos.py`, `risco.py`, `monitoramento.py`, `preferencias.py`, `precisao.py` |
| Comunicação | `notificacoes.py`, `canais.py`, `boletim.py`, `alertas.py` (cadastro original e envio SMTP) |
| Operação | `travas.py`, `execucoes.py`, `registro.py`, `saude.py`, `main.py` |
| Web | `app.py` (sessão, login, CSRF, cabeçalhos, rotas originais), `web_apoio.py` (menu e permissões), `web_painel.py`, `web_localidades.py`, `web_eventos.py`, `web_notificacoes.py`, `web_historico.py`, `web_admin.py` |
| Saídas | `relatorios.py` (CSV e PDF sem dependências) |

## Decisões importantes

**Migrações por `PRAGMA user_version`.** Cada versão tem ida e volta; a ida roda numa transação, com
backup antes. Tabelas antigas mantêm datas locais sem fuso (compatibilidade); as novas usam UTC com
fuso. `saude.hora_local` lê os dois formatos.

**A tabela `notificacoes` é a fila.** Não há broker: cada notificação tem `status`, `tentativas`,
`proxima_tentativa_em` e `travada_ate`. O processador reserva um item com um `UPDATE … WHERE status =
'pendente'` (só um processo vence), envia e conclui. A chave `chave_dedup` (única) impede que a mesma
mudança gere duas notificações. Uma reserva vencida (processo morto durante o envio) vira
**incerta**, e não pendente: o SMTP não garante entrega exatamente uma vez, e reenviar sozinho
poderia duplicar. O canal "app" nasce entregue.

**Classificação do resultado de envio.** `canais.py` devolve enviada, temporária, definitiva ou
ambígua. No SMTP, a etapa em que a falha ocorreu decide: queda durante a transmissão é ambígua;
recusa do destinatário é definitiva; falha de conexão é temporária. No HTTP, 408, 425, 429 e 5xx são
temporárias e timeout é ambíguo.

**Motor de risco.** Para cada fator, o pior valor no horário do evento é comparado com a regra mais
específica (categoria + ambiente > categoria > ambiente > geral). O nível final é o máximo. Cobertura
abaixo de 50% das horas ou dados com mais de 24 h resultam em "Dados insuficientes". A avaliação
guarda fatores, valores, limites, horários e a regra usada, para a tela explicar o resultado.

**Precisão.** `historico_previsoes` guarda cada emissão com a antecedência (contada do primeiro dia
da resposta, que é o "hoje" da cidade). `observacoes_meteorologicas` só recebe dias encerrados com
fonte `obs` ou `comb`. As métricas usam a última emissão de cada antecedência e nunca comparam
previsão com previsão.

**Sessão e permissões.** A sessão guarda `conta_id` e a "geração" da conta; trocar a senha ou o papel
incrementa a geração e derruba as sessões antigas. Cada rota declara a permissão (`exigir`); rotas
públicas são marcadas com `@publica`. As consultas de domínio recebem a conta e filtram por ela.

**Interface sem scripts embutidos.** A CSP é `script-src 'self'`. Os dados dos gráficos vão em
`<script type="application/json">` e são desenhados por `static/graficos.js` (SVG próprio, com teclado
e tabela equivalente). O tema é aplicado por `static/tema.js` antes da página aparecer.

**Mapa sem tiles.** Os provedores públicos de tiles exigem `Referer`, e o sistema usa
`Referrer-Policy: no-referrer`. O mapa é uma projeção equirretangular em SVG, com marcadores agrupados
quando caem no mesmo ponto.

## Escalabilidade e custos

| Cenário | Requisições à Visual Crossing por dia | Observação |
|---|---|---|
| 1 cidade, `--todas` a cada 3 h | ~8 + 1 do `--observacoes` | Cabe no uso sem chave |
| 10 cidades | ~80 + 10 | Recomenda-se `VC_API_KEY` (cota própria em vez de por IP) |
| 50 cidades | ~400 + 50 | Ainda no SQLite; avaliar o plano da API e o intervalo do `--todas` |

O número de contas, localidades e eventos não muda essas contas. O SQLite atende bem uma instituição
(dezenas de usuários simultâneos no site, gravações curtas). Os sinais para mudar de banco seriam
gravações concorrentes frequentes (vários processos de envio) ou várias instituições na mesma
instalação; nesse caso, o caminho seria PostgreSQL, mantendo o SQL simples usado hoje.

### Várias instituições

Hoje uma instalação serve uma instituição (o nome é configurável). Para atender várias na mesma
instalação seria preciso: uma tabela de organizações, a coluna `organizacao_id` em contas,
localidades, eventos, regras, recomendações e configurações, o filtro por organização em todas as
consultas e um papel de superadministrador. A previsão por cidade continuaria compartilhada. Enquanto
isso não for necessário, a recomendação é uma instalação (e um banco) por instituição.

## Testes

`tests/conftest.py` isola cada teste: banco, JSON, backups e logs em pasta temporária, `.env`
ignorado e qualquer acesso à rede (HTTP ou SMTP) faz o teste falhar. As respostas reais gravadas em
`tests/amostra.json` e `tests/amostra_horas.json` alimentam os testes do pipeline, do risco e das
telas.

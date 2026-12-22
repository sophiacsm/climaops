# Fontes de dados e canais avaliados

Avaliação de viabilidade feita em 22/12/2026, lendo as páginas oficiais de cada fonte. Só entram no
código endpoints conferidos nessas páginas; o que não tem API pública documentada **não** é
integrado por raspagem. O catálogo também aparece na tela **Sobre** (gerado por `provedores.py`).

## Resumo

| Fonte | Situação no ClimaOps | Formato | Termos e atribuição |
|---|---|---|---|
| Visual Crossing | **Principal, em uso** | JSON (Timeline API) | Atribuição obrigatória perto dos dados; proibida a redistribuição pública dos dados brutos |
| Open-Meteo | **Opcional, desligada por padrão** (`OPEN_METEO_ATIVO`) | JSON | Grátis só para uso não comercial; CC BY 4.0, link "Weather data by Open-Meteo.com" obrigatório |
| INMET — Alert-AS | Avaliada; os avisos já chegam pela Visual Crossing | RSS 2.0 (não é CAP) | Reprodução permitida citando a fonte |
| CPTEC/INPE | Avaliada, não integrada | XML | Proíbe uso comercial e reprodução sem autorização expressa; citar "CPTEC/INPE" |
| CEMADEN | Sem API pública documentada | Páginas web (mapa interativo, painel de alertas) | Conteúdo sob CC BY-ND 3.0 |
| Defesa Civil | Sem feed público para sistemas | Cell broadcast e SMS aos celulares | — |

## Visual Crossing (principal)

Fornece previsão de 15 dias, horas, condições atuais, observações de dias passados (campo `source`:
`obs`, `comb` ou `fcst`) e avisos oficiais (no Brasil, do INMET, com origem `avisos.inmet.gov.br`).
Uma consulta de 15 dias custa 1 (`queryCost`); consultas de histórico custam 1 por dia. Detalhes de
uso, limites e comportamentos observados estão no README.

## Open-Meteo (opcional)

- **Endpoint:** `https://api.open-meteo.com/v1/forecast`, com `latitude`, `longitude`, `hourly`,
  `daily`, `timezone=auto`, `forecast_days` (até 16) e `wind_speed_unit=kmh` (o padrão já é km/h).
- **Variáveis usadas:** horárias `temperature_2m`, `apparent_temperature`, `precipitation`,
  `precipitation_probability`, `wind_speed_10m`, `wind_gusts_10m`, `uv_index`, `visibility` (em
  metros; o ClimaOps converte para km) e `relative_humidity_2m`; diárias `temperature_2m_max`,
  `temperature_2m_min`, `precipitation_sum`, `precipitation_probability_max`, `wind_gusts_10m_max` e
  `uv_index_max`.
- **Limites do uso gratuito:** menos de 10.000 chamadas por dia, 5.000 por hora e 600 por minuto, por
  IP e aplicação.
- **Uso comercial:** os termos permitem o uso gratuito para sites e apps privados ou sem fins
  lucrativos, sem assinaturas nem anúncios, pesquisa em instituições públicas e conteúdo educacional.
  Produtos comerciais exigem assinatura (o preço não aparece no texto da página de preços; confira no
  site). **Uma escola pública tende a se encaixar no uso gratuito; uma empresa usando o sistema no
  próprio negócio, não.** Em caso de dúvida, consulte a Open-Meteo antes de ligar.
- **Histórico:** a API de arquivo (`https://archive-api.open-meteo.com/v1/archive`) usa reanálise
  (ERA5, com cerca de 5 dias de atraso), e não observação de estação. Por isso o ClimaOps **não** a
  usa como observação para as métricas de precisão.
- **No ClimaOps:** `provedores.OpenMeteo` faz uma requisição (sem repetição automática) e converte a
  resposta para o formato interno; `provedores.comparar` mostra a diferença diária entre as duas
  previsões, só para conferência. Ela **não** é usada para contornar a cota da Visual Crossing.

## INMET — Alert-AS

- O portal do INMET aponta o feed `https://apiprevmet3.inmet.gov.br/avisos/rss` (RSS 2.0, sem chave).
  Cada item traz título, link e uma tabela HTML na descrição com status, evento, severidade, início,
  fim, descrição e área (regiões como "Zona da Mata").
- O feed declara: "O conteudo deste site, podera ser reproduzido desde que citada a fonte".
- **Por que não foi integrado agora:** os mesmos avisos já chegam pela Visual Crossing, com a origem
  identificada; ler o RSS exigiria interpretar o HTML da descrição e associar a área (região) ao
  município, o que precisa de uma amostra validada para não gerar avisos errados. É o próximo passo
  natural se a Visual Crossing deixar de repassar os avisos.
- O endereço `alertas2.inmet.gov.br` não respondeu durante a avaliação.

## CPTEC/INPE

O serviço `http://servicos.cptec.inpe.br/XML/` documenta a busca de cidade
(`/XML/listaCidades?city=...`) e a previsão (`/XML/cidade/{id}/previsao.xml`, 7 dias em
`/XML/cidade/7dias/{id}/previsao.xml`). Os termos dizem que os produtos "não podem ser usados para
propósitos comerciais, copiados integral ou parcialmente para a reprodução em meios de divulgação, sem
a expressa autorização do CPTEC/INPE". A documentação é de 2014. **Não integrado:** exibir os dados a
usuários exigiria essa autorização.

## CEMADEN

O site oferece "Dados Abertos" pelo mapa interativo e um painel de alertas vigentes, mas não foi
encontrada API documentada. O conteúdo é publicado sob CC BY-ND 3.0 (atribuição, sem obras
derivadas). **Não integrado.** A tela de avisos do ClimaOps orienta a consultar os órgãos oficiais.

## Defesa Civil

O serviço "Defesa Civil Alerta" envia alertas direto aos celulares (cell broadcast, pelas operadoras,
sem cadastro). Não há feed público documentado para sistemas. O endereço `idap.mdr.gov.br` não existe
(falha de DNS). **Não integrado.** O ClimaOps sempre orienta: em emergências, siga a Defesa Civil (199).

## Canais de notificação avaliados

| Canal | Situação | Motivo |
|---|---|---|
| Central no sistema | Implementado | Sem custo, sem dependência |
| E-mail (SMTP com TLS) | Implementado | Usa o servidor de e-mail da instituição |
| Telegram (Bot API, `sendMessage`) | Implementado, opcional | Gratuito; exige criar um bot e cada pessoa informar o próprio chat |
| Webhook HTTPS assinado | Implementado | Permite integrar com outros sistemas (inclusive ferramentas que repassam para outros canais) |
| WhatsApp | Não implementado | A API oficial (WhatsApp Business Platform) exige conta empresarial verificada, modelos de mensagem aprovados e é paga (confira a tabela atual da Meta); soluções não oficiais violam os termos. Pode ser alcançado por um webhook para um provedor contratado pela instituição |
| Push no navegador (Web Push) | Não implementado | Exige HTTPS, service worker, chaves VAPID e uma biblioteca de criptografia nova; o navegador precisa ficar com o site autorizado. Avaliar quando o sistema estiver publicado com HTTPS |

A fila de notificações já trata cada canal pela mesma interface (`canais.py`): um canal novo só
precisa implementar `enviar` e classificar o resultado (enviada, temporária, definitiva ou ambígua).

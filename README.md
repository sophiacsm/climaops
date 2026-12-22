# ClimaOps — Inteligência Climática Operacional

O ClimaOps responde a uma pergunta: **como as condições meteorológicas previstas podem impactar as
atividades que tenho programadas?** Ele acompanha a previsão das localidades cadastradas, classifica
o risco de cada evento com regras configuráveis, avisa os responsáveis e guarda o histórico para
medir a precisão da previsão.

> O ClimaOps **apoia decisões** e **não substitui** os órgãos oficiais de meteorologia e de proteção e
> defesa civil (INMET, Defesa Civil — 199, CEMADEN). A classificação de risco é **interna**: não é aviso
> oficial nem probabilidade de desastre, e o sistema **nunca cancela** uma atividade sozinho.

Feito com Python, Flask e SQLite, sem serviços pagos. Funciona no Windows, no Linux e no macOS. A
cidade de referência é Juiz de Fora, MG. Veja também: [CHANGELOG.md](CHANGELOG.md),
[ROADMAP.md](ROADMAP.md), [ARCHITECTURE.md](ARCHITECTURE.md), [SECURITY.md](SECURITY.md),
[CONTRIBUTING.md](CONTRIBUTING.md) e [docs/FONTES_DE_DADOS.md](docs/FONTES_DE_DADOS.md).

## O que o sistema faz

| Módulo | O que oferece |
|---|---|
| **Painel** | Resumo da localidade escolhida: condições atuais com a idade da observação, eventos dos próximos 7 dias por nível de risco, avisos oficiais vigentes, chuva do dia, gráficos de 24 horas e de 15 dias |
| **Previsão** | Abas de 24 horas, 3, 7 e 15 dias, com gráficos interativos e tabelas equivalentes; consulta avulsa de qualquer cidade |
| **Localidades** | Cadastro com categoria (escola, empresa, residência…), favoritas, ativação, comparação de até 4 localidades e acesso concedido a gestores |
| **Mapa** | Posição relativa das localidades e o pior risco de cada uma, sem mapa de fundo (veja o motivo em "Limitações") |
| **Eventos** | Atividades com data, horário, ambiente (interno, externo, parcial), participantes, responsáveis e plano de contingência |
| **Central de riscos** | Eventos futuros ordenados pelo risco, com o fator que pesou, o horário de pico e as recomendações |
| **Avisos oficiais** | Avisos vigentes e recentes, com a origem (`avisos.inmet.gov.br`) |
| **Notificações** | Central no próprio sistema, e-mail, Telegram e webhooks, com fila persistente e boletim diário |
| **Histórico e precisão** | Todas as versões da previsão de cada dia, comparadas com o observado depois (MAE, viés, Brier) |
| **Relatórios** | Riscos, precisão e versões em CSV (abre no Excel) e PDF |
| **Preferências** | Perfil de uso, nível mínimo, canais, período de silêncio, boletim e webhooks |
| **Administração** | Contas, assinantes por cidade, regras de risco, recomendações, fila de envio, auditoria e configurações |
| **Sobre** | Como o risco é calculado, fontes de dados e privacidade |

O cadastro original continua funcionando: pessoas sem conta podem receber, por e-mail, os alertas de
tempo severo de uma cidade (agora em **Administração › Assinantes por cidade**).

## Início rápido (para quem acabou de receber o código)

Você **não precisa de nenhuma senha, chave ou conta** para começar. Não há senha guardada no
código: quem roda o sistema cria o próprio administrador no primeiro acesso.

**1. Instale** (requer Python 3.10 ou mais recente; abra o terminal na pasta do projeto)

Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Linux ou macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

> Se o PowerShell recusar o `Activate.ps1`, rode antes
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` ou use `.venv\Scripts\python app.py` no passo 2.

**2. Inicie o servidor**

```bash
python app.py
```

O terminal mostra um quadro como este (a senha muda a cada vez):

```text
==================================================================
  PRIMEIRO ACESSO (ainda não há administrador)

  1. Abra http://127.0.0.1:5000 no navegador.
  2. Em "Senha de instalação", digite:  k7mp-x3qa-9fht
  3. Crie seu administrador com seu e-mail e uma senha só sua.
  ...
==================================================================
```

**3. Crie o seu administrador.** Abra <http://127.0.0.1:5000>, digite a senha de instalação do
quadro, seu nome, um e-mail (não precisa ser real: nada é enviado sem configuração) e uma senha
com pelo menos 10 caracteres. Pronto: daqui em diante, entre com **esse e-mail e essa senha**.

**4. Use.** Em **Previsão**, consulte uma cidade (por exemplo `Juiz de Fora,BR`); em
**Localidades** e **Eventos**, cadastre um lugar e uma atividade e veja o risco calculado na
**Central de riscos**. Para encerrar o servidor, use `Ctrl+C` no terminal.

### Senhas: perguntas frequentes

| Situação | O que fazer |
|---|---|
| Onde está a senha de instalação? | No quadro **PRIMEIRO ACESSO** do terminal onde você rodou `python app.py`. Ela só existe enquanto não houver administrador. |
| Reiniciei o servidor e a senha não funciona | Ela muda a cada início. Use a do quadro mais recente. |
| Quero uma senha de instalação fixa | Copie `.env.example` para `.env` e preencha `ADMIN_SENHA`. |
| Esqueci a senha da minha conta | Rode `python main.py --redefinir-senha SEU_EMAIL` e abra o link mostrado (vale 1 hora). |
| Recebi uma cópia que já tem banco (`tempo.db`) e não conheço nenhuma conta | `python main.py --redefinir-senha qualquer@email` lista os e-mails dos administradores; rode de novo com um deles. Ou apague/renomeie o `tempo.db` para começar do zero. |
| Criei outra conta e o convite não chegou | Sem servidor de e-mail configurado, os e-mails (convites, links de recuperação, alertas) são **impressos no terminal** do servidor, em vez de enviados. Copie o link de lá. |

Quem tem acesso ao terminal do servidor já controla o banco de dados; por isso os comandos acima
não pedem senha. Pela web, ninguém entra sem e-mail e senha.

### O que funciona sem configurar nada

Tudo. As configurações do `.env` são **opcionais** e servem para ir além do uso local:

| Sem configurar | Comportamento |
|---|---|
| Chave da Visual Crossing (`VC_API_KEY`) | A API é usada sem chave, com um limite diário por endereço IP. Para mais consultas, crie uma conta gratuita em <https://www.visualcrossing.com/> |
| Servidor de e-mail (`SMTP_*`) | **Modo simulação**: os e-mails aparecem no terminal |
| Senha de instalação (`ADMIN_SENHA`) | Uma senha temporária aparece no terminal |

Para configurar, copie `.env.example` para `.env` (`copy` no Windows, `cp` no Linux/macOS) e
preencha só o que for usar. O `.env` guarda segredos: **não o compartilhe** (ele já está no
`.gitignore`).

### Compartilhar o código

Envie o código **sem** os arquivos gerados no uso, que podem conter nomes, e-mails e senhas
cifradas: `.env`, `tempo.db`, `backups/`, `logs/`, `dados_json/` e `.venv/`. Num repositório git
isso já acontece pelo `.gitignore`; num `.zip`, exclua-os à mão. Quem receber o código começa pelo
**Início rápido** acima, com um banco novo.

> **Pasta no OneDrive:** a sincronização pode bloquear o banco e sincronizar milhares de arquivos
> do `.venv`. Se isso atrapalhar, crie o ambiente virtual fora da pasta e aponte `CAMINHO_BANCO`
> e `DIR_BACKUPS` para outro lugar.

Ao abrir um banco de uma versão anterior, o esquema é migrado sozinho, **com backup antes** e sem
perder dados (veja "Banco de dados"). Para rodar os testes, instale também `requirements-dev.txt`
(veja "Testes").

## Contas e acessos

1. O primeiro administrador é criado na **Configuração inicial**, como no Início rápido. A senha
   de instalação serve uma única vez; depois, cada pessoa entra com o próprio e-mail e senha.
2. Em **Administração › Contas**, crie as outras contas. Cada pessoa recebe um convite por e-mail
   (válido por 72 horas; no modo simulação, o link aparece no terminal) e define a própria senha:
   o administrador nunca a conhece.
3. Também pelo terminal: `python main.py --criar-admin EMAIL --nome "Nome"` cria um administrador
   e mostra o link de convite; `python main.py --redefinir-senha EMAIL` mostra um link para
   trocar a senha.

### Papéis

| Papel | Pode |
|---|---|
| **Usuário** | Suas localidades, seus eventos, sua central de notificações, preferências e histórico |
| **Gestor** | Também vê as localidades a que recebeu acesso, a central de riscos delas e gera relatórios |
| **Administrador** | Tudo: contas, assinantes, regras de risco, recomendações, fila de envio, auditoria, configurações e saúde |

Cada conta só vê o que é seu ou o que lhe foi concedido: os dados de outra conta respondem como
"página não encontrada".

## Configuração (`.env`)

| Variável | Para que serve | Em branco |
|---|---|---|
| `VC_API_KEY` | Chave da Visual Crossing | Usa a API sem chave |
| `SMTP_HOST`, `SMTP_PORT` | Servidor de e-mail, sempre com TLS: STARTTLS ou, na porta 465, TLS direto | Modo simulação; a porta padrão é 587 |
| `SMTP_USUARIO`, `SMTP_SENHA` | Login no servidor | Envia sem login |
| `SMTP_REMETENTE` | Endereço do remetente | Usa `SMTP_USUARIO` |
| `ADMIN_SENHA` | Senha de instalação fixa (cria o primeiro administrador) | Gera uma temporária a cada execução e a mostra no terminal |
| `URL_PUBLICA` | Endereço usado nos links dos e-mails | `http://127.0.0.1:5000`, que só abre no próprio computador |
| `APP_HOST`, `APP_PORT` | Interface e porta do servidor | `127.0.0.1` e `5000` |
| `FLASK_SECRET_KEY` | Chave das sessões | Gera uma nova a cada inicialização (todos saem ao reiniciar) |
| `TELEGRAM_BOT_TOKEN` | Token do bot do Telegram, para o canal Telegram | Canal desligado |
| `OPEN_METEO_ATIVO` | Liga a Open-Meteo como fonte de conferência (**só uso não comercial**) | Desligada |
| `CAMINHO_BANCO` | Local do banco | `tempo.db`, na pasta do projeto |
| `DIR_JSON`, `DIR_BACKUPS`, `DIR_LOGS` | Pastas dos JSON, dos backups e dos logs | Na pasta do projeto |
| `LIMITE_DIARIO_API` | Teto de requisições HTTP à API por dia | Sem teto |

Caminhos relativos partem da pasta do projeto. Limites de alertas, cache, retenção e sessão ficam em
[config.py](config.py). Nome da instituição, tentativas de envio e horário padrão do boletim são
editados em **Administração › Configurações**; regras de risco e recomendações, nas telas próprias.

## Linha de comando

```bash
python main.py                      # processa a cidade padrão (Juiz de Fora,BR)
python main.py "São Paulo,BR"       # processa outra cidade
python main.py --sem-alertas        # atualiza os dados sem enviar e-mails
python main.py --todas              # atualiza as cidades acompanhadas e reclassifica os eventos
python main.py --notificacoes       # gera os boletins do dia e envia a fila de notificações
python main.py --observacoes        # busca o observado nos dias passados (precisão)
python main.py --monitorar          # reclassifica os eventos com os dados já gravados (sem API)
python main.py --criar-admin EMAIL --nome "Nome"   # cria um administrador e mostra o convite
python main.py --redefinir-senha EMAIL             # mostra um link para trocar a senha (1 hora)
python main.py --importar ARQ.json  # importa um JSON antigo para o banco, sem enviar alertas
python main.py --dump ARQ.sql       # exporta o banco como script SQL
python main.py --saude              # relatório de saúde do sistema
python main.py --backup             # backup manual do banco
python main.py --restaurar ARQ.db --confirmar   # restaura um backup
python main.py --limpar             # mostra o que a retenção removeria (--confirmar remove)
python main.py --reverter-esquema N --confirmar # desfaz migrações acima da versão N
```

Os comandos terminam com código 0 em caso de sucesso, 1 se houve falha e 2 quando falta
`--confirmar`. Cada execução fica registrada na tabela `execucoes`, com status (`sucesso`,
`parcial`, `falha` ou `ignorada`) e contadores.

O dump e os backups incluem nomes e e-mails: trate os arquivos como dado pessoal.

## Agendamento

| Comando | Frequência sugerida | Consome a API? |
|---|---|---|
| `main.py --todas` | a cada 3 horas | Sim: 1 requisição por cidade acompanhada (o cache dura 60 min) |
| `main.py --notificacoes` | a cada 15 minutos | Não |
| `main.py --observacoes` | 1 vez por dia, de manhã | Sim: 1 requisição por cidade com dias passados pendentes |

Uma cidade é acompanhada quando tem assinante confirmado ou localidade ativa. As de eventos mais
próximos são atualizadas primeiro. Uma única requisição por cidade é compartilhada por todas as
localidades, contas e eventos dela.

**Linux ou macOS (cron).** Rode `crontab -e` e adicione:

```cron
0 */3 * * * cd /caminho/projeto_tempo && .venv/bin/python main.py --todas >> climaops.log 2>&1
*/15 * * * * cd /caminho/projeto_tempo && .venv/bin/python main.py --notificacoes >> climaops.log 2>&1
30 7 * * * cd /caminho/projeto_tempo && .venv/bin/python main.py --observacoes >> climaops.log 2>&1
```

**Windows (Agendador de Tarefas).** No PowerShell, ajuste o caminho e rode:

```powershell
$pasta = "C:\caminho\projeto_tempo"
function Novo-Agendamento($nome, $argumentos, $intervalo) {
    $acao = New-ScheduledTaskAction -Execute "cmd.exe" `
        -Argument "/c .venv\Scripts\python.exe main.py $argumentos >> climaops.log 2>&1" -WorkingDirectory $pasta
    $gatilho = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval $intervalo
    Register-ScheduledTask -TaskName $nome -Action $acao -Trigger $gatilho
}
Novo-Agendamento "ClimaOps-Previsao" "--todas" (New-TimeSpan -Hours 3)
Novo-Agendamento "ClimaOps-Notificacoes" "--notificacoes" (New-TimeSpan -Minutes 15)
Novo-Agendamento "ClimaOps-Observacoes" "--observacoes" (New-TimeSpan -Days 1)
```

Para remover: `Unregister-ScheduledTask -TaskName "ClimaOps-Previsao"` (e os demais).

Só uma execução de cada tipo roda por vez: se outra disparar antes, termina como `ignorada`, com
código 0. As travas expiram sozinhas se o processo morrer. Uma vez por dia, o `--todas` também faz o
backup automático do banco.

## Como o risco é calculado

Para cada evento, o pior valor previsto **hora a hora, no horário do evento**, é comparado com três
limites por fator: moderado, alto e crítico. Os fatores são intensidade e probabilidade de chuva,
sensação térmica alta e baixa, vento médio, rajadas, índice UV, risco de tempo severo, visibilidade
e avisos oficiais vigentes (pela severidade informada pelo órgão).

- **Regra mais específica vence:** categoria e ambiente, depois só a categoria, depois só o
  ambiente, depois a regra geral. As regras são editadas em **Administração › Regras de risco**.
- **Nível final** = o mais alto entre os fatores. Cada classificação mostra o fator, o valor, o
  limite, o horário e a regra que pesaram, além das recomendações do nível.
- **Dados insuficientes** quando menos da metade das horas do evento está coberta ou quando a
  previsão tem mais de 24 horas. Sem previsão para a data, o evento fica "aguardando previsão":
  nenhuma estimativa é inventada.
- Cada mudança de classificação fica no histórico do evento e pode gerar notificação.

## Notificações

- **Canais:** central no sistema (sempre), e-mail (só com consentimento da conta), Telegram (com
  `TELEGRAM_BOT_TOKEN` e o chat informado nas preferências) e webhooks HTTPS assinados com HMAC-SHA256
  no cabeçalho `X-ClimaOps-Assinatura` (até 5 por conta). WhatsApp e push no navegador não estão
  implementados; veja [docs/FONTES_DE_DADOS.md](docs/FONTES_DE_DADOS.md#canais-de-notificacao-avaliados).
- **Quando notifica:** aumento ou redução do risco de um evento (a redução é opcional por evento),
  mudança relevante na previsão com o risco mantido, aviso oficial vigente na cidade das suas
  localidades (uma vez por aviso), boletim diário e falha no monitoramento. Respeita o
  nível mínimo, os tipos escolhidos e o período de silêncio (exceto no nível crítico).
- **Responsáveis do evento** recebem por e-mail só depois de confirmar o endereço (confirmação
  dupla) e podem parar de receber por um link.
- **Fila persistente:** cada envio é uma linha da tabela `notificacoes`, com chave contra duplicidade.
  O `--notificacoes` reserva cada item antes de enviar, então duas execuções não enviam o mesmo. Falhas
  temporárias são repetidas com espera crescente (1 min, 4 min, 16 min… até 6 horas), até o máximo
  de tentativas. Recusas definitivas viram "falhou".
- **Resultado ambíguo:** se a conexão cai depois de o servidor de e-mail começar a receber a
  mensagem, ou se o processo morre no meio do envio, a notificação vira **"entrega incerta"** e não é
  reenviada sozinha, para não duplicar. O administrador decide em **Administração › Fila de envio**.
- **Boletim diário:** resumo de hoje e amanhã das localidades escolhidas, avisos vigentes e eventos
  das próximas 48 horas, no horário definido nas preferências. Se a previsão do dia não estiver
  atualizada, o boletim diz isso.

## Histórico e precisão

Cada coleta guarda a versão da previsão de cada dia (`historico_previsoes`), com a antecedência. O
`--observacoes` busca depois o que foi **observado** nos dias já encerrados (dias com fonte `obs` ou
`comb` na Visual Crossing). Só então as métricas são calculadas:

- **MAE** (erro absoluto médio) e **viés** (previsto − observado) das temperaturas máxima e mínima e da
  chuva, por antecedência (0 = previsão do próprio dia, 1 = da véspera…);
- **Brier** da chuva, com "dia chuvoso" = chuva observada ≥ 1 mm (0 é perfeito; 0,25 equivale a dizer
  sempre 50%).

Uma previsão nunca é comparada com outra previsão como se fosse observação. Sem observações, a tela
diz que ainda não há dados.

## Alertas por cidade (cadastro original)

Avaliados para hoje e os próximos 2 dias, na data da própria cidade, para assinantes que confirmaram o
e-mail.

| Regra | Dispara quando |
|---|---|
| Calor intenso | máxima ≥ 35 °C |
| Frio intenso | mínima ≤ 5 °C |
| Chuva forte | chuva ≥ 30 mm **e** probabilidade ≥ 60% |
| Rajadas de vento | rajada ≥ 60 km/h |
| Índice UV | **desligada** (veja abaixo) |
| Risco de tempo severo | `severerisk` ≥ 70 |

Um campo nulo nunca dispara alerta. As regras ficam em `REGRAS_ALERTA` no `config.py`.

**Por que o UV está desligado:** a regra original era UV ≥ 11, mas a Visual Crossing documenta o
`uvindex` de 0 a 10. O alerta nunca disparava, e baixar para 10 faria disparar em quase todo dia de sol
do verão. Para ligar com limite 10, troque `"ativa"` para `True` na regra `uv`. O limite de
`severerisk` passou de 50 para 70, onde a documentação da API começa a considerar o risco alto.

Também entram os avisos oficiais do campo `alerts` (no Brasil, do INMET). Cada e-mail reúne os
alertas novos do assinante em *Avisos oficiais* e *Alertas calculados pelo sistema*; um alerta já
enviado só volta se piorar pela margem definida em `config.py`. Sem `SMTP_HOST`, os e-mails são
impressos no terminal (modo simulação).

**Confirmação e descadastro:** nenhum alerta é enviado sem confirmação por clique (filtros de e-mail
abrem os links sozinhos), e todo e-mail traz um link de descadastro que apaga os dados da pessoa
(também pelo cabeçalho `List-Unsubscribe`). **Para os links funcionarem fora do seu computador,
defina `URL_PUBLICA`.**

## Limites da API

A API funciona sem chave, mas o limite é controlado pelo IP público e pode ser dividido com outras
aplicações na mesma rede. Por isso, o sistema:

- pede só os campos usados e faz **uma requisição por cidade**, compartilhada por todos;
- reaproveita o JSON salvo por 60 minutos;
- repete em caso de HTTP 429, 5xx ou falha de rede, até 4 tentativas, com esperas de 1, 2 e 4 s ou
  o valor de `Retry-After` (teto de 30 s), e faz uma pausa de 3 s entre cidades no lote;
- depois de um HTTP 429, **suspende todas as chamadas por 15 minutos**, inclusive as do site;
- conta as requisições por dia em `uso_api` e respeita `LIMITE_DIARIO_API`, se definido.

O sistema não tenta contornar esses limites: não troca de chave, de IP nem de fonte quando a cota
acaba. Para um volume previsível, crie uma conta na Visual Crossing e preencha `VC_API_KEY`.

### Comportamentos observados na API

Testados sem chave em novembro e dezembro de 2026; a documentação não cobre os três primeiros:

- **Sem datas, vêm só 8 dias.** O sistema pede `next14days`, que devolve 15 dias com o mesmo custo.
- **Gzip obrigatório.** Sem `Accept-Encoding: gzip`, a resposta é HTTP 400.
- **Grafias diferentes da mesma cidade** resolvem para pontos a poucos metros. O sistema une as
  respostas a até 5 km com o mesmo nome de município.
- **Condições atuais atrasadas.** `currentConditions` pode vir com várias horas de atraso; o painel
  mostra o horário da observação e avisa quando ela é antiga.

## Atribuição obrigatória

O uso gratuito da API exige atribuição perto dos dados. O sistema exibe
**"Dados meteorológicos fornecidos por Visual Crossing Weather"**, com link para
<https://www.visualcrossing.com/>, nas telas, nos e-mails, nos relatórios CSV e PDF, na saída da
linha de comando e no cabeçalho do dump SQL. Mantenha esse texto em qualquer novo lugar que mostrar
os dados; ele não pode ficar só em uma página de créditos. Os termos também proíbem redistribuir
publicamente os dados brutos: os relatórios e o JSON são para uso interno. Se a Open-Meteo for
ligada, a atribuição dela ("Weather data by Open-Meteo.com", CC BY 4.0) também é obrigatória.

Dados meteorológicos fornecidos por [Visual Crossing Weather](https://www.visualcrossing.com/)

## Publicar na rede

O `python app.py` usa o servidor de desenvolvimento do Flask, próprio para uso local. Para publicar:

1. Defina `FLASK_SECRET_KEY` e `URL_PUBLICA` (com `https://`) no `.env`.
2. Use um servidor de produção, como o `waitress`, na pasta do projeto:
   ```bash
   pip install waitress
   waitress-serve --listen=127.0.0.1:5000 app:app
   ```
3. Coloque na frente um proxy reverso com HTTPS. Com `URL_PUBLICA` em `https://`, o cookie de sessão
   passa a ser `Secure`.

## Operação: saúde, logs, backup e retenção

**Saúde.** `python main.py --saude` mostra o relatório; no site, o painel fica em `/sistema`
(administradores). O endereço `/saude` devolve JSON para monitores externos: sem login, só o estado
geral e a versão; com permissão, o relatório completo. Responde HTTP 503 quando o banco está
inacessível.

**Logs.** Cada linha de `logs/cli.log` e `logs/web.log` é um JSON com horário em UTC, nível, origem,
mensagem e o identificador da execução. E-mails, tokens, chave da API e senhas são mascarados. Ações
relevantes de cada conta (login, contas, regras, exclusões, consentimentos, relatórios) ficam também
em **Administração › Auditoria**.

**Backup.** Cópia pela API de backup do SQLite, conferida com `PRAGMA integrity_check`. Automático
antes de migrações, restaurações e limpezas, e uma vez por dia no `--todas`; os 10 automáticos mais
novos são mantidos, e os manuais (`--backup`) nunca são apagados.

**Restauração:** pare o agendamento e o site; rode `python main.py --restaurar backups/ARQUIVO.db`
para ver o que vai acontecer e repita com `--confirmar` (o banco atual é guardado antes); confira
com `--saude`. Um backup de versão antiga do esquema é migrado ao abrir.

**Retenção.** `python main.py --limpar` mostra o plano; nada é apagado sem `--confirmar` (que faz
backup antes). Prazos: JSON com mais de 365 dias, cadastros nunca confirmados há mais de 30 dias,
registros de alertas com mais de 180 dias, execuções com mais de 180 dias, uso da API com mais de 365
dias, previsões horárias de dias passados há mais de 30 dias e notificações finalizadas com mais de
365 dias. Previsões diárias, histórico de versões e observações não são removidos (são a base das
métricas).

## Banco de dados

O esquema é versionado com `PRAGMA user_version` em [migracoes.py](migracoes.py) (versão atual: 5).
As migrações pendentes são aplicadas numa única transação, depois de um backup automático; se uma
falhar, nada é alterado. `--reverter-esquema N --confirmar` desfaz as versões acima de N.

| Versão | Tabelas |
|---|---|
| 1 (original) | `cidades`, `consultas`, `previsoes_diarias`, `usuarios` (assinantes), `alertas_enviados` |
| 2 | `execucoes`, `uso_api`, `travas`, `estado_sistema` |
| 3 | `contas`, `tokens_conta`, `logs_auditoria`, `localidades_monitoradas`, `acessos_localidades`, `eventos`, `eventos_responsaveis`, `destinatarios_email`, `riscos_eventos`, `regras_risco`, `recomendacoes`, `previsoes_horarias`, `condicoes_atuais`, `historico_previsoes`, `avisos_oficiais` |
| 4 | `notificacoes` (também é a fila), `perfis`, `preferencias_usuarios`, `configuracoes`, `webhooks` |
| 5 | `observacoes_meteorologicas` |

As tabelas originais guardam datas na hora local do servidor, sem fuso; as novas usam UTC com fuso
explícito. Detalhes em [ARCHITECTURE.md](ARCHITECTURE.md).

## Testes

```bash
pip install -r requirements-dev.txt
pytest
```

Os testes não acessam a rede: a API, o SMTP, o Telegram e os webhooks são simulados, e qualquer
tentativa de conexão real faz o teste falhar. `tests/amostra.json` e `tests/amostra_horas.json` são
respostas reais da API. São cobertos, entre outros: migrações, backup e restauração, travas
concorrentes, motor de risco, fila de notificações (duplicidade, reserva, backoff, resultado
ambíguo), permissões e isolamento entre contas, CSRF, LGPD, métricas de precisão e relatórios.

## Estrutura

```
config.py            configurações e leitura do .env
api_clima.py         acesso à Visual Crossing (retry, backoff, chave opcional)
provedores.py        catálogo de fontes e a Open-Meteo (opcional)
consumo.py           controle de consumo da API
armazenamento.py     arquivos JSON e cache
banco.py             SQLite: conexão, upserts, histórico, observações, assinantes
migracoes.py         migrações versionadas (v1 a v5), com volta
backup.py, travas.py, execucoes.py, registro.py, saude.py, retencao.py   operação
contas.py            contas, papéis, senhas, tokens e auditoria
localidades.py       localidades monitoradas e acessos
eventos.py           eventos e responsáveis
risco.py             motor de risco (puro, sem banco)
monitoramento.py     aplica o motor aos eventos e escolhe as cidades prioritárias
notificacoes.py      notificações, fila, reserva e repetição
canais.py            central, e-mail, Telegram e webhook
preferencias.py      perfis de uso, preferências e configurações gerais
boletim.py           boletim diário
precisao.py          observações e métricas de precisão
relatorios.py        CSV e PDF (gerador próprio, sem dependências)
alertas.py           alertas por cidade e envio de e-mail
pipeline.py          processamento de cidade, lote, cadastro e monitoramento
main.py              linha de comando
app.py, web_*.py     aplicação Flask (login, painel, localidades, eventos, notificações, histórico, admin)
templates/, static/  telas, estilo, ícones e gráficos (sem scripts embutidos nem externos)
tests/               testes com pytest
docs/                fontes de dados e canais avaliados
```

## Limitações conhecidas

- **Mapa sem fundo:** os serviços públicos de mapas exigem o cabeçalho `Referer`, que o ClimaOps não
  envia por privacidade. O mapa mostra as posições relativas e a tabela com as coordenadas.
- **Fontes oficiais:** os avisos do INMET chegam pela Visual Crossing. CEMADEN e Defesa Civil não
  têm API pública documentada; o CPTEC proíbe reprodução sem autorização. Veja
  [docs/FONTES_DE_DADOS.md](docs/FONTES_DE_DADOS.md).
- **WhatsApp e push** não estão implementados (custos e requisitos descritos no mesmo documento).
- O bloqueio de tentativas de login por endereço fica na memória do processo; atrás de um proxy
  reverso, todos os acessos parecem vir do mesmo endereço. O bloqueio por conta fica no banco.
- Os tokens de confirmação e descadastro dos **assinantes por cidade** (cadastro original) não
  expiram e ficam sem hash; os tokens de contas expiram e são guardados como hash.
- As métricas de precisão só aparecem depois de alguns dias de coleta: dependem de previsões
  guardadas e de observações de dias encerrados.
- A próxima execução agendada não aparece no painel de saúde: o cron e o Agendador de Tarefas não
  informam isso à aplicação.

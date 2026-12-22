# Changelog

Mudanças relevantes do ClimaOps. As versões seguem o [versionamento semântico](https://semver.org/lang/pt-BR/).

## [2.0.0] — 2026-12-22 — Fases 2 a 5: ClimaOps

Versão maior: o acesso por senha única deu lugar a contas individuais. Os dados existentes são
preservados; o banco migra sozinho da versão 2 para a 5, com backup antes.

### Adicionado
- **Contas individuais** (`contas.py`): papéis administrador, gestor e usuário; senhas com hash
  (Werkzeug), mínimo de 10 caracteres; bloqueio da conta após 5 erros (15 min); convite e
  recuperação de senha por link com validade, guardado só como hash SHA-256; sessões derrubadas ao
  trocar a senha, mudar o papel ou desativar a conta; trilha de auditoria (`logs_auditoria`).
- **Configuração inicial** (`/instalacao`): a `ADMIN_SENHA` passa a ser a senha de instalação do
  primeiro administrador; sem ela, uma senha temporária aparece num quadro "PRIMEIRO ACESSO" no
  terminal, e a própria tela explica onde procurá-la. Também `main.py --criar-admin` e
  `main.py --redefinir-senha` (link de troca de senha, para quem esqueceu). O README ganhou um
  "Início rápido" para quem recebe o código, sem nenhuma configuração.
- **LGPD:** exportação dos próprios dados (`/conta/meus-dados.json`), exclusão da própria conta com
  senha, consentimento explícito para e-mail e descadastro em um clique.
- **Interface nova:** barra lateral recolhível com 13 módulos, modo claro e escuro, ícones próprios,
  gráficos interativos acessíveis (teclado, dicas e tabelas equivalentes), estados de carregamento,
  vazio e erro, rótulos de risco com símbolo e texto (não só cor), impressão e alto contraste.
- **Localidades** (`localidades.py`): categorias, favoritas, ativação, comparação, mapa relativo e
  acesso concedido a gestores, com isolamento entre contas.
- **Eventos** (`eventos.py`): ambiente, participantes, responsáveis com confirmação dupla do e-mail,
  plano de contingência e status.
- **Motor de risco** (`risco.py`, `monitoramento.py`): 10 fatores hora a hora, regras configuráveis por
  categoria e ambiente (a mais específica vence), níveis Baixo, Moderado, Alto, Crítico e Dados
  insuficientes, explicação de cada classificação, recomendações e histórico. `--monitorar`.
- **Perfis de uso** (8) e **preferências**: nível mínimo, canais, tipos, período de silêncio e boletim.
- **Central de notificações** (`notificacoes.py`, `canais.py`): central no sistema, e-mail, Telegram e
  webhooks assinados; fila persistente com chave contra duplicidade, reserva com prazo, repetição com
  espera crescente, máximo de tentativas e estado "entrega incerta" para resultado ambíguo do SMTP.
  `--notificacoes`.
- **Avisos oficiais na central:** cada aviso vigente na cidade de uma localidade ativa vira uma
  notificação para o dono e os gestores com acesso, uma única vez.
- **Boletim diário** (`boletim.py`).
- **Histórico e precisão** (`precisao.py`): versões da previsão por antecedência, observações de dias
  encerrados (`--observacoes`), MAE, viés e Brier por antecedência, só contra observações.
- **Relatórios** (`relatorios.py`): riscos, precisão e versões em CSV (com proteção contra fórmulas) e
  PDF, sem dependências novas.
- **Camada de provedores** (`provedores.py`) com o catálogo das fontes avaliadas e a Open-Meteo como
  fonte opcional de conferência (`OPEN_METEO_ATIVO`, só para uso não comercial).
- **Administração:** contas, assinantes, regras de risco, recomendações, fila de envio, auditoria e
  configurações gerais.
- Documentação: `ROADMAP.md`, `ARCHITECTURE.md`, `CONTRIBUTING.md`, `docs/FONTES_DE_DADOS.md` e um
  workflow de testes para GitHub Actions.

### Alterado
- O formulário antigo virou as telas **Previsão** (consulta avulsa) e **Administração › Assinantes
  por cidade**; as rotas `/consultar`, `/usuarios`, `/confirmar` e `/descadastrar` continuam.
- O `--todas` atualiza primeiro as cidades com eventos mais próximos e inclui as cidades das
  localidades ativas; depois de atualizar, reclassifica os eventos.
- A retenção também remove previsões horárias antigas e notificações finalizadas.
- O SMTP informa em que etapa falhou, para distinguir falha definitiva, temporária e ambígua.

### Migrações
- v3: contas, localidades, eventos, risco, previsões horárias, histórico e avisos oficiais.
- v4: notificações (fila), perfis, preferências, configurações e webhooks.
- v5: observações meteorológicas.

## [1.1.0] — 2026-12-22 — Fase 1: fundação e robustez

### Adicionado
- **Migrações versionadas** do banco (`migracoes.py`), com `PRAGMA user_version`, transação única,
  backup automático antes de migrar e reversão (`--reverter-esquema N --confirmar`).
- **Backup e restauração** (`backup.py`): backup manual (`--backup`), diário no `--todas`, antes de
  migrações, restaurações e limpezas; verificação de integridade; rotação dos automáticos;
  restauração com cópia prévia do estado atual (`--restaurar ARQ --confirmar`).
- **Travas entre processos** (`travas.py`), guardadas no SQLite e com prazo de expiração: só um
  `--todas` por vez, e envio de alertas serializado entre o agendamento e o site.
- **Registro de execuções** (`execucoes.py`): identificador, status e contadores de cada comando.
- **Controle de consumo da API** (`consumo.py`): uso diário na tabela `uso_api`, suspensão de 15 min
  após HTTP 429 e teto diário opcional (`LIMITE_DIARIO_API`).
- **Logs estruturados** em JSON (`registro.py`), com rotação e mascaramento de e-mails, tokens,
  chave da API e senhas.
- **Saúde do sistema** (`saude.py`): `--saude`, `/saude` (JSON; resumo sem login, completo com
  login) e o painel `/sistema`.
- **Política de retenção** (`retencao.py`): `--limpar` mostra o plano; com `--confirmar`, faz backup
  e remove.
- SMTP na porta 465 (TLS direto), além do STARTTLS.
- `requirements-dev.txt`, `SECURITY.md` e este changelog.

### Corrigido
- A regra **"UV ≥ 11" nunca disparava**: a Visual Crossing documenta o `uvindex` de 0 a 10. A regra
  passou a ser desligável (`"ativa"`) e fica desligada; o sistema agora aponta limites inalcançáveis.
- **Envio duplicado** possível quando duas rotinas avaliavam alertas ao mesmo tempo.
- A **união de cidades por proximidade** podia juntar municípios vizinhos; agora exige também o
  mesmo nome de município.
- A tela de consulta mostrava **o primeiro dia do arquivo como "Hoje"** quando a data atual não estava
  nos dados. Agora informa a ausência e mostra quando os dados foram coletados, com aviso se estiverem
  desatualizados.
- No `--todas`, um erro inesperado em uma cidade (como banco ocupado) interrompia as demais.
- E-mails sem os cabeçalhos `Date` e `Message-ID`, o que favorecia a classificação como spam.
- Backups criados no mesmo segundo podiam ser ordenados errado e apagados pela rotação.

### Alterado
- E-mails separam **Avisos oficiais** (com o domínio de origem) de **Alertas calculados pelo
  sistema**, com o aviso de que o sistema não substitui os órgãos oficiais. A tela também distingue
  os dois.
- A sessão do site expira depois de 60 minutos sem uso ou de 12 horas após o login.
- Cabeçalho `Content-Security-Policy`; a confirmação de remoção saiu do HTML para `static/app.js`.
- `pytest` saiu de `requirements.txt` e foi para `requirements-dev.txt`; as dependências têm teto de
  versão principal.

### Banco de dados
- Esquema v2: tabelas `travas`, `execucoes`, `uso_api` e `estado_sistema`, e índice em
  `alertas_enviados(enviado_em)`. Nenhuma tabela existente foi alterada.

## [1.0.0] — 2026-11

Versão original: previsão da Visual Crossing com cache, JSON e SQLite; alertas por e-mail com
confirmação, descadastro e deduplicação; formulário web com senha única.

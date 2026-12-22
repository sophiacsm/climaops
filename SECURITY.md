# Segurança e privacidade

## O que está protegido

| Área | Proteção |
|---|---|
| Contas | Uma conta por pessoa, com papel (administrador, gestor, usuário) e permissões checadas em cada rota |
| Senhas | Hash do Werkzeug (nunca guardadas em texto), mínimo de 10 caracteres, comparação em tempo constante, mesma resposta para e-mail inexistente e senha errada |
| Força bruta | Bloqueio da conta por 15 min após 5 erros (no banco) e do endereço por 5 min após 5 erros (na memória do processo); também vale para a recuperação de senha e a configuração inicial |
| Configuração inicial | Só existe enquanto não há administrador e exige a senha de instalação (`ADMIN_SENHA` ou a temporária mostrada no terminal) |
| Linha de comando | `--criar-admin` e `--redefinir-senha` não pedem senha: quem acessa o terminal do servidor já controla o banco. Mostram links de uso único com validade, e ficam na auditoria |
| Convite e recuperação | Links aleatórios, de uso único, com validade (72 h e 1 h), guardados só como hash SHA-256; a recuperação responde igual exista ou não a conta |
| Sessão | Cookie `HttpOnly`, `SameSite=Lax` e `Secure` quando `URL_PUBLICA` usa HTTPS; expira com 60 min sem uso ou 12 h após o login; é derrubada ao trocar a senha, mudar o papel ou desativar a conta; o login descarta a sessão anterior |
| Isolamento | Cada consulta filtra pela conta; localidades e eventos de outra conta respondem como inexistentes (404). Gestores só veem o que lhes foi concedido |
| Formulários | Token CSRF em todo POST, exceto nos links com token dos e-mails |
| Redirecionamento | Depois do login, só caminhos internos são aceitos |
| Navegador | `Content-Security-Policy` sem scripts embutidos ou externos, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`; envios limitados a 1 MB |
| E-mails | Só com TLS; consentimento explícito da conta; confirmação dupla dos responsáveis de eventos e dos assinantes; descadastro em um clique (`List-Unsubscribe`) |
| Webhooks | Só HTTPS, sem seguir redirecionamentos, assinatura HMAC-SHA256 com segredo por webhook, mostrado uma única vez |
| Relatórios CSV | Células que começam com `=`, `+`, `-`, `@` ou tabulação recebem `'` na frente (sem fórmulas no Excel) |
| Auditoria | Login, falhas, contas, papéis, regras, recomendações, configurações, consentimentos, exportações, exclusões e relatórios ficam em `logs_auditoria`, com IP |
| Chave da API e tokens | Nunca aparecem em mensagens de erro; nos logs, e-mails, tokens, chave da API e senhas são mascarados |
| Saúde | `/saude` sem login mostra só o estado geral e a versão |
| Dados brutos | O JSON e os relatórios exigem login (os termos da Visual Crossing proíbem a distribuição pública) |

## Dados pessoais (LGPD)

O sistema guarda: nome, e-mail, papel, fuso e preferências das contas; localidades, eventos e
responsáveis (nome e e-mail); notificações; registros de auditoria com IP; e, no cadastro original,
nome, e-mail e cidade dos assinantes. Esses dados estão no banco, **nos backups** (`backups/`) e
**no dump SQL** (`--dump`). No modo simulação de e-mail, as mensagens (com links) são impressas no
terminal: se a saída for para um arquivo, trate-o como dado pessoal.

Direitos do titular, pela própria conta (**Minha conta**):

- **acesso e portabilidade:** "Baixar meus dados" gera um JSON com os dados da conta, sem senha nem
  tokens;
- **exclusão:** "Excluir minha conta" (exige a senha) apaga a conta, as localidades, os eventos, as
  preferências e as notificações dela; os registros de auditoria ficam sem o vínculo com a pessoa;
- **consentimento:** o e-mail só é usado com a opção ligada nas preferências, e todo e-mail traz um
  link para parar de receber.

Minimização e retenção: `python main.py --limpar --confirmar` remove cadastros nunca confirmados após
30 dias, registros de alertas após 180 dias, previsões horárias antigas após 30 dias e notificações
finalizadas após 365 dias (prazos em `config.py`).

Se a pasta do projeto estiver no OneDrive ou em outro serviço de sincronização, o banco e os backups
também vão para a nuvem. Use `CAMINHO_BANCO` e `DIR_BACKUPS` para guardá-los em outro lugar.

## Publicação

Veja a seção "Publicar na rede" do README. Em resumo: defina `FLASK_SECRET_KEY` e `URL_PUBLICA`
(HTTPS), use um servidor de produção (como o `waitress`) e um proxy reverso com HTTPS. Depois da
configuração inicial, a `ADMIN_SENHA` não dá mais acesso a nada; pode ser removida do `.env`.

## Limitações conhecidas

- O bloqueio por endereço fica na memória do processo e, atrás de um proxy reverso, vale para todos
  os acessos ao mesmo tempo (o bloqueio por conta, no banco, continua valendo).
- Os tokens dos links de confirmação e descadastro dos **assinantes por cidade** (cadastro original)
  não expiram e ficam no banco sem hash.
- Não há autenticação em dois fatores.
- O segredo dos webhooks fica no banco em texto, porque é necessário para assinar cada envio.

## Como relatar um problema

Não abra um relato público com detalhes de uma falha de segurança. Envie a descrição diretamente ao
responsável pelo projeto, com os passos para reproduzir, e aguarde a correção antes de divulgar.

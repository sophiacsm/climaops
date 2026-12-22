# Como contribuir

## Ambiente

```bash
python -m venv .venv            # no Windows: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest
```

Se a pasta estiver no OneDrive, crie o ambiente virtual fora dela.

## Regras do projeto

- **Interface em português brasileiro**, com textos curtos e diretos. Risco nunca é comunicado só por
  cor: use o selo com símbolo e rótulo (`selo_risco`).
- **Sem dependências novas** sem necessidade clara. Hoje: Flask, requests, python-dotenv e tzdata.
- **Sem scripts embutidos** nos templates (a CSP bloqueia). JavaScript vai em `static/`; dados para
  scripts, em `<script type="application/json">`.
- **Atribuição:** qualquer tela, e-mail, relatório ou saída que mostre dados meteorológicos leva a
  atribuição da fonte (macro `atribuicao()` ou `config.ATRIBUICAO_COMPLETA`).
- **Classificação interna:** onde houver nível de risco, mostre também que ele não é aviso oficial
  (macro `aviso_classificacao()` ou `notificacoes.AVISO_RESPONSABILIDADE`).
- **Nada inventado:** sem dado, mostre que não há dado. Nunca preencha previsão para datas fora do
  alcance da API nem use previsão como observação.
- **Isolamento:** toda consulta de domínio recebe a conta e filtra por ela. Rotas novas declaram a
  permissão com `exigir(...)` ou são marcadas com `@publica`.
- **Banco:** mudanças de esquema só por uma nova versão em `migracoes.py`, com ida e volta, sem apagar
  dados existentes. Nunca edite uma migração que já foi aplicada em produção.
- **Consumo da API:** uma requisição por cidade; respeite `consumo.py` e o cache. Não crie mecanismos
  para contornar limites de fornecedores.
- **Segredos:** nada de senhas, tokens ou chaves no código, nos logs ou nos testes. Use o `.env`.

## Testes

- Os testes não podem acessar a rede: o `conftest.py` faz qualquer chamada real falhar. Simule com
  as fixtures `api_falsa` e `smtp_falso`.
- Toda funcionalidade nova vem com testes, incluindo os casos de erro e de permissão.
- Para mudanças visuais, rode o site (`python app.py`) e confira as telas no modo claro e no escuro.

## Mudanças

Registre no [CHANGELOG.md](CHANGELOG.md) o que muda para quem usa, na seção da próxima versão.
Problemas de segurança seguem o [SECURITY.md](SECURITY.md), não um relato público.

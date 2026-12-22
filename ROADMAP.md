# Roadmap

O que foi entregue em cada fase e o que fica para depois. Datas no formato dia/mês/ano.

## Entregue

| Fase | Versão | Conteúdo |
|---|---|---|
| 1. Fundação e robustez | 1.1.0 (22/12/2026) | Migrações versionadas, backup e restauração, travas, registro de execuções, controle de consumo da API, logs estruturados, saúde, retenção |
| 2. Contas, localidades, eventos e risco | 2.0.0 (22/12/2026) | Contas individuais com papéis, configuração inicial, convite e recuperação, auditoria, LGPD; localidades e eventos com isolamento; motor de risco com regras configuráveis e recomendações; nova interface |
| 3. Notificações | 2.0.0 | Central, e-mail, Telegram e webhooks; fila persistente com repetição e "entrega incerta"; perfis de uso, preferências e boletim diário; avisos oficiais na central |
| 4. Histórico, precisão e relatórios | 2.0.0 | Versões da previsão, observações, MAE, viés e Brier por antecedência, relatórios CSV e PDF |
| 5. Fontes e documentação | 2.0.0 | Camada de provedores, Open-Meteo opcional, avaliação das fontes oficiais e dos canais, documentação de arquitetura, segurança e contribuição, workflow de testes |

## Próximos passos sugeridos

Em ordem de valor para quem usa, sem serviços pagos:

1. **Leitura direta do RSS do INMET** como segunda fonte de avisos, depois de validar uma amostra e a
   associação das regiões aos municípios ([docs/FONTES_DE_DADOS.md](docs/FONTES_DE_DADOS.md)).
2. **Expiração e hash dos tokens dos assinantes por cidade** (cadastro original), como já é feito
   nos tokens das contas.
3. **Autenticação em dois fatores** (TOTP) para administradores.
4. **Push no navegador**, quando o sistema estiver publicado com HTTPS.
5. **Comparação com a Open-Meteo na tela de previsão**, para instalações de uso não comercial.
6. **Repositório git e CI:** o workflow `.github/workflows/testes.yml` já está pronto e passa a rodar
   assim que o projeto estiver num repositório do GitHub.

## Fora do escopo por enquanto

- Várias instituições na mesma instalação (veja "Várias instituições" em
  [ARCHITECTURE.md](ARCHITECTURE.md)).
- Troca do SQLite por PostgreSQL: só quando houver gravações concorrentes frequentes.
- WhatsApp pela API oficial: exige conta empresarial e é pago.

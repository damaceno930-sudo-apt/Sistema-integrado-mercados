# Plano de melhorias — Sistema Integrado Mercados

**Revisado em:** 08/12/2026
**Direção:** monólito modular Flask, SQLite central no servidor LAN e cliente PDV dedicado.
**Regra de escopo:** não implementar emissão nem integração fiscal/NFC-e/NF-e até solicitação explícita do usuário.

## Estado inicial desta revisão

- A venda do PDV já grava venda, itens, pagamento em dinheiro, baixa de estoque e Kardex em transação; o UUID local fornece idempotência.
- O cliente PDV separado já mantém fila SQLite local, sincroniza em segundo plano e mostra contagens/recusas. Há teste com reinício de processos reais de teste, além de testes da interface Chromium.
- Está implementado o fluxo central de vendas recusadas: payload original, correções versionadas, justificativas, trilha de eventos, permissão `PDV_VENDAS_CONCILIAR`, reenvio transacional e proteção contra conflito de UUID. Neste ciclo, a suíte Python completa passou com **138 testes**; os 12 testes de núcleo JavaScript e verificações de sintaxe também passaram.
- As fases 0–2 foram concluídas e sincronizadas na branch `feat/monolito-modular-pdv`, commit `401df14`. O PR #1 continua aberto para `main`; não foi feito merge.
- O checkout aceita somente dinheiro. A autorização eletrônica existente é simulada e não deve ser tratada como liquidação real.

## Fase 0 — Plano, baseline e gestão de mudanças

**Objetivo:** manter um roteiro verificável, reconhecer a implementação existente e tornar as mudanças de banco reproduzíveis.

### Entregas

- [x] Registrar neste documento o estado atual, os limites de escopo e os critérios de conclusão.
- [x] Executar e registrar a suíte completa e as verificações de sintaxe/diff antes e depois das mudanças.
- [x] Introduzir migrações SQLite versionadas, aditivas e transacionais, com teste de atualização de um banco anterior e de backup/restore.
- [x] Preservar contratos HTTP e dados existentes; documentar como aplicar/inspecionar migrações.
- [x] Após fechar as fases 0–2 e executar os gates, sincronizar branch e PR existente com o GitHub; não fazer merge.

### Critérios de aceite

- Um banco existente sobe para a versão atual por migrações identificadas e idempotência de bootstrap, sem perder dados.
- Uma falha de migração não deixa versão parcialmente marcada como aplicada.
- O histórico de versões e a integridade do diff são verificáveis.

## Fase 1 — Segurança e consistência da venda

**Objetivo:** garantir que vendas concorrentes ou malformadas não causem duplicidade nem baixa incorreta de estoque.

### Entregas

- [x] Somar quantidades repetidas do mesmo produto antes de comparar com o saldo disponível.
- [x] Condicionar a baixa a saldo suficiente e verificar o resultado do `UPDATE` dentro da mesma transação; rejeitar explicitamente saldo negativo no fluxo de venda.
- [x] Detectar UUID reutilizado com payload comercial divergente e retornar conflito, preservando a venda existente.
- [x] Testar corrida de duas conexões pelo último saldo, rollback em falha intermediária, itens duplicados, payload divergente, limite/arredondamento de desconto e repetição idempotente.
- [x] Manter apenas dinheiro habilitado, sem apresentar simulação como aprovação real.
- [x] Descrever comportamento atual de estoque e decisões ainda não tomadas, sem alterar regra além de impedir que uma venda ultrapasse o saldo disponível de forma acidental.

### Critérios de aceite

- Nunca há venda, pagamento, baixa ou Kardex parcial em falha.
- Duas vendas concorrentes não consomem juntas quantidade maior que o saldo.
- UUID repetido com conteúdo igual continua idempotente; conteúdo divergente não é sucesso silencioso.
- Descontos seguem a regra já existente no servidor e são testados nos limites.

### Limites/decisões

A política geral de estoque negativo fora do checkout, cancelamento/estorno e alterações de limites de desconto não serão inventadas nesta fase. Até definição explícita, a finalização deve bloquear consumo acima do saldo efetivamente disponível.

## Fase 2 — Cliente PDV dedicado, seguro e operável

**Objetivo:** preservar a separação do ERP e tornar a operação e recuperação do terminal verificáveis, sem alegar homologação física que ainda não ocorreu.

### Entregas de software

- [x] Proteger endpoints locais do cliente contra chamadas cross-site/sem sessão local, mantendo a aplicação limitada a loopback.
- [x] Permitir provisionamento do segredo do terminal via variável de ambiente, com precedência sobre configuração em arquivo; não imprimir credenciais, tokens ou payloads sensíveis nos logs.
- [x] Implementar encerramento coordenado da thread de sincronização e testar parada durante espera/requisição e retomada da fila.
- [x] Corrigir o empacotamento para não apagar artefatos preexistentes em `dist`; validar pacote em diretório temporário.
- [x] Oferecer serviço/autostart Linux reversível com usuário de menor privilégio e persistência fora do diretório do pacote, documentando upgrade/rollback sem apagar configuração/fila.
- [x] Atualizar documentação de instalação, provisionamento, operação, logs, segurança e resolução de recusas.
- [x] Testar permissões de arquivos, configuração ausente/corrompida, credencial por ambiente, proteção das rotas locais, fila offline, recusa definitiva, restart/shutdown e upgrade sem perda de estado.

**Evidências em sandbox (06/12/2026):** suíte completa `python3 -m unittest discover -s tests -p 'test_*.py' -v`: **130 testes aprovados**; `compileall`, `node --check` em todos os JS, `bash -n` nos scripts e `git diff --check` aprovados. O build `.deb` foi executado numa cópia temporária: os mesmos 130 testes passaram, metadados/arquivos do pacote foram inspecionados e um sentinel preexistente em `dist` foi preservado. Unidade systemd verificada sintaticamente em raiz temporária. Isso não representa instalação/homologação numa loja.

### Validações operacionais ainda necessárias

A conclusão de software não equivale à homologação em loja. Instalação limpa/upgrade no equipamento real, política TLS/CA para servidor fora do loopback, credenciais exclusivas por terminal, autologin/kiosk, perda real de rede/energia, leitor/balança/impressora e ACL no Windows dependem do ambiente e/ou de decisão do responsável. Nenhuma dessas compatibilidades será declarada validada sem teste no equipamento correspondente.

### Critérios de aceite

- O cliente não expõe rotas ERP; APIs administrativas permanecem protegidas também no servidor.
- A fila sobrevive a término/reinício e cada UUID é processado sem perda ou duplicidade silenciosa.
- O serviço pode ser instalado, parado, atualizado e removido preservando fila/configuração por padrão.
- O build não remove artefatos existentes fora de sua área temporária.

## Fase 3 — Pagamentos seguros

**Estado de software concluído:** somente dinheiro pode concluir venda. A autorização eletrônica legada está bloqueada (HTTP 501 `NAO_CONFIGURADO`), sem fabricar aprovação/NSU. O status de recebimento em dinheiro é explicitamente nomeado `RECEBIDO_DINHEIRO`.

**Limite pendente de decisão/integração:** não há adquirente/TEF real. A fase de integração eletrônica permanece aguardando escolha de provedor/equipamento, contrato, credenciais e regras para timeout, conciliação, cancelamento/estorno e liquidação. Nenhum pagamento eletrônico real foi ativado.

## Fase 4 — Sessão de caixa e fechamento

**Implementada e testada:** sessão por combinação terminal + operador; abertura com valor zero permitida; bloqueio de sessões simultâneas duplicadas; totais esperados por meio derivados das vendas e movimentos; fechamento com contagens, justificativa obrigatória para divergência e autorização/PIN de gerente; movimentos de reforço/sangria; nova sessão permitida após fechamento. Vendas novas exigem sessão aberta correspondente e gravam seu ID.

**Cliente offline:** cache local preserva o ID da sessão original. A venda enfileirada mantém esse ID; fechamento remove cache; sincronização de venda vinculada a sessão fechada é recusada explicitamente pelo servidor e não é reatribuída a uma sessão nova. Reenvio idempotente já registrado continua seguro após fechar.

**Dinheiro/troco e gaveta:** PDV envia o valor recebido em dinheiro, servidor valida que recebido = total + troco, e caixa contabiliza o valor líquido (sem somar o troco). Cliente local tem adaptador ESC/POS opt-in, desativado por padrão; após aceite remoto ou aceite local na fila offline, tenta abrir uma vez por linha de pagamento, usando chave estável derivada do UUID da venda e da ordem canônica das linhas. Timeout fica como resultado desconhecido e não gera repetição automática.

**Pendente de hardware:** confirmar modelo e manual de impressora/gaveta, conexão, compatibilidade ESC/POS/pino/duração do pulso e permissões locais antes de ativar. A impressora não confirma fisicamente a abertura; `COMANDO_ENVIADO` é somente confirmação de transmissão. Pagamentos eletrônicos continuam desabilitados e portanto ainda não disparam pagamento real.

## Fase 5 — Compras, recebimento, estoque e cadastros

**Implementada e testada:** cadastro e consulta de fornecedores; criação e consulta/listagem de compras com itens e recebimentos; recebimento físico aceito em transação; parcelas a pagar somente após aceitação; chave idempotente estrita com hash de payload (reutilização divergente é rejeitada); custo médio ponderado; lotes, validade, identificação adicional de produto e baixa FEFO que ignora lotes vencidos. SKU (`codigo_interno`) permanece obrigatório e pesquisável; consulta também reconhece EAN e identificadores adicionais/QR.

**Limites operacionais:** fornecedores e compras estão disponíveis por API autenticada (permissão `COMPRAS_GERIR`), com busca/lista/detalhe; ainda não há tela dedicada de compras no ERP. Interface de leitor USB é compatível com entrada tipo teclado/HID e aceita identificadores imprimíveis até 128 caracteres; não houve teste físico de modelo específico. Recebimento parcial é representado, mas rotinas amplas de devolução, inventário/ajuste e relatórios gerenciais não estão incluídas. Contas a pagar não devem ser criadas antes de recebimento aceito.

## Evidências desta continuação (08/12/2026)

- `python3 -m pytest -q`: **145 aprovados** após migração do valor recebido, validação de troco e integração idempotente de abertura por linha de pagamento.
- `compileall` de módulos/servidor/cliente/testes, `node --check` nos scripts do PDV, testes do núcleo JS (**12 aprovados**) e `git diff --check`: aprovados no mesmo estado final.
- O comando ESC/POS não foi testado em impressora/gaveta real. Não há homologação física de leitor, integração eletrônica ou operação fiscal.
- Alterações locais ainda não commitadas/sincronizadas. PR #1 permanece aberto; não fazer merge na `main` sem autorização explícita.

## Decisões a tomar quando as fases dependentes forem iniciadas

- Política de estoque negativo fora do checkout e de inventário/ajuste.
- Regra de cancelamento/estorno e autorização necessária.
- Provedor e meios de pagamento, incluindo timeout e conciliação.
- Modelo de sessão de caixa e tratamento de divergência.
- Fornecedores, compras, unidade/custo, recebimento e quando surge conta a pagar.
- Necessidade de lote/validade, crediário e integração com equipamentos.
- TLS e gestão de credenciais conforme infraestrutura e sistemas operacionais realmente usados.

## Fora do escopo

- Integração fiscal, emissão ou comunicação com API fiscal/NFC-e/NF-e sem solicitação explícita posterior.
- Habilitar PIX/cartões como se a autorização simulada fosse real.
- Reescrever o sistema como microserviços ou trocar SQLite sem necessidade demonstrada.
- Alegar validação de hardware, segurança de rede ou instalação em loja sem execução no ambiente correspondente.
- Fazer merge na `main` sem autorização explícita.


## Melhorias de fluxo financeiro, devolução, estoque e impressão — 09/12/2026

- [x] Expor criação idempotente de contas a pagar e receber. Repetições com o mesmo conteúdo retornam os mesmos títulos; reutilização da chave com conteúdo divergente é rejeitada. O ator autenticado fica registrado na auditoria.
- [x] Expor baixas parciais/totais de contas a pagar e receber. Cada movimento grava usuário, valor, horário e chave idempotente; o saldo e o status são atualizados na mesma transação.
- [x] Validar recebíveis associados a uma venda finalizada, ao cliente vinculado e ao total líquido ainda não coberto por títulos.
- [x] Registrar devoluções em cabeçalho e itens auditáveis. Para devolução ligada à venda, limitar a quantidade cumulativa ao item vendido e calcular o ressarcimento pelo valor líquido original, sem confiar no preço enviado pelo terminal.
- [x] Para produto controlado por lote, devolver somente com venda e alocação original disponíveis; repor os lotes consumidos e registrar o Kardex com o lote correspondente. Devolução avulsa desse produto é bloqueada.
- [x] Bloquear cancelamento integral após qualquer devolução parcial ligada à venda, evitando estorno e reposição duplicados. Cancelamento integral continua restrito a pagamento em dinheiro e exige PIN de gerente, motivo e sessão aberta.
- [x] Expor recibo recuperável e página HTML imprimível com aviso não fiscal. Expor também relatório histórico imprimível de fechamento. O cliente PDV encaminha as páginas autenticado pelo servidor central.
- [x] Manter explícitas as funções sem suporte: pagamento eletrônico real segue desativado; crédito de loja não é aceito porque ainda não existe saldo/razão próprio; impressão e periféricos não foram homologados fisicamente.

**Validação em sandbox:** `pytest -q` — 176 testes aprovados; `node tests/js/test_nucleo.js` — 12 testes aprovados; `node --check` dos scripts do PDV e impressão, `compileall` de servidor/cliente/módulos/testes e `git diff --check` aprovados.

**Limites pendentes:** o conteúdo imprimível e a abertura do diálogo do navegador foram testados em software, mas não a impressão física em impressora térmica específica. Leitor, balança e gaveta também não foram testados em hardware real. A contagem cíclica de produto controlado por lote permanece bloqueada até haver fluxo de contagem por lote.

As alterações permanecem locais na branch `feat/monolito-modular-pdv`, sem commit, push ou merge. O PR para `main` não foi mesclado.

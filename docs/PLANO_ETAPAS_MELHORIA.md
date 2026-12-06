# Plano de melhorias — Sistema Integrado Mercados

**Revisado em:** 06/12/2026
**Direção:** monólito modular Flask, SQLite central no servidor LAN e cliente PDV dedicado.
**Regra de escopo:** não implementar emissão nem integração fiscal/NFC-e/NF-e até solicitação explícita do usuário.

## Estado inicial desta revisão

- A venda do PDV já grava venda, itens, pagamento em dinheiro, baixa de estoque e Kardex em transação; o UUID local fornece idempotência.
- O cliente PDV separado já mantém fila SQLite local, sincroniza em segundo plano e mostra contagens/recusas. Há teste com reinício de processos reais de teste, além de testes da interface Chromium.
- Está implementado o fluxo central de vendas recusadas: payload original, correções versionadas, justificativas, trilha de eventos, permissão `PDV_VENDAS_CONCILIAR`, reenvio transacional e proteção contra conflito de UUID. O baseline informado antes deste ciclo era 117 testes; após as alterações, 130 testes passaram, incluindo Chromium/E2E.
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

**Correção preventiva concluída:** a rota legada de autorização eletrônica agora responde HTTP 501 com `NAO_CONFIGURADO`; o serviço não fabrica aprovação nem NSU. O checkout continua aceitando somente dinheiro. Os testes focados confirmaram o bloqueio e a preservação das permissões; a suíte completa após a mudança passou com **131 testes**.

**Estado técnico verificado:** ainda não há integração real com adquirente/TEF. `venda_pagamentos` não tem referência idempotente externa nem histórico de estados. A rota bloqueada não habilita PIX/cartões; nenhum provedor foi escolhido ou integrado.

**Próximo passo bloqueado por decisões de negócio:** escolher provedor/meios e equipamento, definir quando a venda/estoque se tornam definitivos, timeout/resultado desconhecido e política de consulta/reconciliação, além de cancelamento/estorno e permissões. A implementação deve distinguir pendente/aprovado/recusado/timeout/cancelado/estornado, correlacionar a venda e o pagamento, usar idempotência e não manter transação SQLite aberta durante chamada de rede.

**Aceite:** testes de sucesso, recusa, timeout, repetição e cancelamento/estorno; cada pagamento consultável por referência; nenhuma falsa indicação de liquidação.

## Fase 4 — Sessão de caixa e fechamento

**Estado técnico verificado:** existem as tabelas `caixas_sessoes` e `caixas_movimentos` e permissões declaradas, mas não há ciclo funcional de abertura/fechamento associado a rotas. A finalização do PDV não associa nem valida `sessao_caixa_id`; o campo em vendas é anulável. Ainda não há totais de fechamento por meio.

**Próximo passo bloqueado por decisões de negócio:** definir escopo da sessão (terminal, operador ou combinação), abertura/valor inicial, totais esperados e contados por meio, diferenças/justificativa, reabertura, sangria/suprimento, permissões e tratamento de vendas offline sincronizadas após o fechamento. Só então vincular cada venda à sessão resolvida pelo servidor.

**Aceite:** totais reproduzíveis a partir das transações; nenhuma venda atribuída silenciosamente a sessão inexistente/fechada; trilha de ações e permissões testadas.

## Fase 5 — Compras, recebimento, estoque e relatórios

**Estado técnico verificado:** não há cadastro normalizado de fornecedores nem tabelas de compras/itens/recebimentos. `contas_pagar` guarda nome livre de fornecedor e não se vincula a recebimento; `produtos`, `estoque_kardex` e o serviço financeiro existente podem ser reutilizados. Não há lotes/validade.

**Próximo passo bloqueado por decisões de negócio:** confirmar fonte/cadastro de fornecedores; estados de pedido e recebimento parcial; divergência/devolução e conversões de unidade; quando nasce a conta a pagar; regras de custo e inventário/ajuste. Evitar obrigação financeira duplicada; incluir lote/validade/FEFO somente se a operação confirmar perecíveis.

**Aceite:** recebimentos e movimentos atômicos; divergências visíveis; sem obrigação financeira duplicada; relatórios reconciliados com registros de origem; auditoria e permissões testadas.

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

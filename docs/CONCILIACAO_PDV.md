# Conciliação de vendas recusadas do PDV

## Escopo e regras

O fluxo cobre exclusivamente recusas de negócio na finalização de vendas do PDV. Não inclui emissão fiscal, NFC-e, NF-e ou integração com API fiscal. O PDV de frente de loja continua separado da retaguarda ERP.

Uma recusa é registrada centralmente quando a rota de finalização devolve um erro de regra de negócio. A resposta permanece sendo erro para o caixa; não se simula aprovação. O cliente PDV mantém sua cópia local quando a venda veio da fila offline.

O payload recebido originalmente é imutável. Cada correção autorizada gera uma nova versão com usuário, data e justificativa. O UUID da tentativa e o terminal não podem ser alterados. O servidor continua sendo a fonte de preço e revalida estoque, limite de desconto e pagamento antes de gravar a venda. Neste módulo, somente dinheiro está habilitado.

## Persistência compatível

`DatabaseManager` aplica o bootstrap legado `database/schema.sql` e a migração versionada `database/migrations/0001_pdv_reconciliacao.sql`. A migração cria as estruturas aditivamente e registra número, nome e SHA-256 em `schema_migrations` na mesma transação; não remove dados nem altera as tabelas atuais:

- `pdv_vendas_recusadas`: UUID único, terminal, operador, payload original, payload vigente corrigido, motivo/código original, estado, timestamps, usuário/justificativa da resolução e eventual vínculo com a venda.
- `pdv_vendas_recusadas_correcoes`: snapshots imutáveis numerados por recusa, usuário e justificativa.
- `pdv_vendas_recusadas_eventos`: trilha de registro, correção, tentativas, conciliação e encerramento.

A exportação CSV existente não inclui essas tabelas, pois armazenam payloads operacionais potencialmente sensíveis. O backup SQLite completo as inclui. Uma migração aplicada não deve ser editada: correções futuras devem usar novo arquivo numerado. Na restauração de uma cópia anterior, o bootstrap e as migrações pendentes são aplicados na inicialização normal.

## Estados e transições

- `ABERTA`: aguardando análise; pode receber correções versionadas, reenvio ou encerramento justificado.
- `CONCILIADA`: venda criada no reenvio ou encontrada com o mesmo UUID e conteúdo compatível; contém `venda_id`.
- `RESOLVIDA_SEM_REENVIO`: encerrada por gerente/administrador sem criar uma venda pelo fluxo de conciliação.

O reenvio executa a venda, baixa de estoque, vínculo e evento de conciliação na mesma transação SQLite. A transação `BEGIN IMMEDIATE`, o UUID original e as restrições únicas evitam submissão concorrente ou duplicidade. Uma falha de validação desfaz a venda, mantém a recusa aberta e registra o motivo da tentativa.

Se já existir venda com o UUID, o serviço compara terminal, itens/quantidades, pagamentos, desconto e troco. Se os dados divergirem, retorna HTTP 409, mantém a recusa aberta e vincula a venda encontrada para conferência. Não sobrescreve a venda nem trata uma correção divergente como sucesso. O preço unitário recebido do cliente não é usado como autoridade.

Se o caixa concluir normalmente, após uma recusa anterior, com o mesmo UUID, o fluxo de finalização vincula e fecha o caso central na mesma transação.

## Acesso e APIs

A permissão `PDV_VENDAS_CONCILIAR` protege os endpoints de lista, detalhe, correção, reenvio e encerramento. É concedida por padrão a ADMIN e GERENTE, mas negada a OPERADOR/VENDEDOR; permissões individuais continuam configuráveis. A autorização é feita no servidor, não depende do link oculto na tela.

- `GET /api/pdv/recusas?status=ABERTA|CONCILIADA|RESOLVIDA_SEM_REENVIO|TODAS`
- `GET /api/pdv/recusas/<id>`
- `PUT /api/pdv/recusas/<id>/correcao` com `payload` e `justificativa`
- `POST /api/pdv/recusas/<id>/reprocessar` com `justificativa`
- `POST /api/pdv/recusas/<id>/encerrar` com `justificativa`

O payload detalhado só é entregue a usuários com a permissão específica. A interface do ERP permite filtrar, consultar original e correções, editar JSON da versão seguinte, reenviar ou encerrar. Cada ação exige justificativa; encerramento inclui confirmação explícita no navegador.

## Testes

`tests/test_pdv_reconciliacao.py` cobre aplicação aditiva do schema, permissão por perfil, versões de correção, falha sem venda parcial, reenvio idempotente, encerramento, captura de recusa, reconciliação após aceitação normal e conflito entre UUID existente e payload divergente. `tests/test_identidade_visual.py` cobre a abertura do detalhe no Chromium e o link oculto para o operador.

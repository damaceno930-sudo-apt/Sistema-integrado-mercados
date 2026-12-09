# Análise de viabilidade — maquininhas, PDV e financeiro

**Data:** 06/12/2026
**Escopo:** avaliação e roteiro; este documento não implementa integração, não habilita pagamentos eletrônicos e não altera regras do caixa.
**Arquivo de referência:** `Integracao_Maquininhas_PDV_Financeiro.md`, elaborado para outro produto (“Gestão & PDV”, linha 1.6.3). O conceito é aproveitável, mas suas rotas, tabelas, telas e exemplos não devem ser copiados sem adaptação.

## 1. Conclusão executiva

**É tecnicamente viável integrar pagamentos presenciais ao Sistema Integrado Mercados**, mas não existe uma integração genérica que funcione com qualquer maquininha. A viabilidade concreta depende de selecionar produto, modelo de terminal, contrato, sistema operacional e canal técnico (TEF, API remota ou SDK SmartPOS), além de homologar cada combinação.

O projeto atual tem uma base útil: monólito modular Flask, SQLite, venda centralizada no servidor LAN, cliente PDV isolado para o operador, fila offline durável e transação idempotente por UUID. O caminho de dinheiro já é funcional. O risco principal é a semântica da fila offline: uma tentativa de pagamento eletrônico pode ter sido aprovada externamente mesmo que o caixa perca a resposta. Tratar esse caso como simples falha de rede e reenviar uma venda ou cobrança poderia gerar duplicidade, baixa de estoque incorreta ou informação financeira falsa.

A implementação deve, portanto, introduzir um ciclo persistente de **tentativa → estado verificável → finalização única da venda → recebível/repasse**, separado do envio comum de vendas offline. O pagamento deve ser consultado pela mesma referência/idempotency key antes de uma nova tentativa; aprovação externa e gravação local precisam ser recuperáveis após falha ou reinício.

Por segurança, a rota legada de autorização simulada já está bloqueada: retorna HTTP 501 com estado `NAO_CONFIGURADO`, e o serviço não fabrica aprovação ou NSU. O checkout permanece somente em dinheiro até existir uma integração real aprovada e testada. **Nenhuma integração fiscal, NFC-e/NF-e ou API fiscal faz parte desta proposta.**

## 2. Diferença entre o sistema do arquivo e este sistema

O arquivo anexado apresenta uma boa visão funcional e operacional, mas foi escrito para outro software e menciona estrutura própria (conversão de pedidos, agente, telas e estados daquela aplicação). Para este repositório, os principais pontos de partida são:

- `modules/pdv/service.py` calcula preço no servidor e finaliza venda, itens, pagamento, baixa de estoque e Kardex em uma transação SQLite. Só aceita `DINHEIRO`; usa UUID local para impedir duplicidade.
- `cliente_pdv/pdv_app.py` mantém fila local e sincroniza vendas quando consegue alcançar o servidor. Essa fila serve para reapresentar venda já registrada localmente, não resolve sozinha a incerteza de uma cobrança de cartão/Pix já iniciada em um provedor externo.
- `modules/pagamentos/service.py` não tem adaptador real. A autorização eletrônica simulada foi retirada e está explicitamente indisponível.
- `venda_pagamentos` já registra forma, valor, parcelas, adquirente, bandeira, NSU e estado, mas não possui referência idempotente do provedor, histórico de eventos, ciclo de timeout/recuperação nem liquidação/repasse conciliado.
- `contas_receber` é voltada a parcelas de crédito de clientes; não representa recebíveis de adquirentes. `contas_pagar` guarda fornecedor em texto livre e não é um livro de repasses de cartão.
- Há tabelas preliminares `caixas_sessoes` e `caixas_movimentos`, mas não há um fluxo completo de abertura/fechamento conectado à venda; o PDV não vincula nem valida uma sessão aberta.
- O cliente PDV instalado neste projeto é um serviço local com pacote Linux `.deb`; ele não pode presumir acesso direto a um pinpad USB/serial, SDK nativo ou terminal SmartPOS sem confirmação do fornecedor e do modelo.

Assim, dá para reaproveitar o modelo de operação e os requisitos de segurança do arquivo, mas a integração deve ser desenhada em torno do serviço de pagamentos, da finalização existente do PDV, das migrações SQLite e da topologia real do servidor.

## 3. Viabilidade por tipo de equipamento

| Caminho | Viabilidade para este sistema | Condições e limitações |
|---|---|---|
| **POS remoto integrado (Wi-Fi/4G) por API da operadora** | Boa candidata para primeiro piloto, se o produto permitir criar pedido vinculado a terminal e verificar o resultado. | Credencial fica no servidor. Se o servidor estiver só na LAN e o provedor exigir webhook, será necessário webhook público confiável (por exemplo, um relay/VPS) ou consulta de saída autenticada feita pela loja. O provedor, contrato, terminais e notificações precisam ser confirmados. Wi-Fi/4G, por si só, não significa que o POS aceite comando remoto. |
| **TEF com pinpad USB/serial** | Possível, mas condicionada à homologação do TEF, adquirente, pinpad e sistema operacional. | Exige agente/serviço local no computador do caixa, protocolo do fornecedor, exclusividade de uso do pinpad e tratamento de confirmação/cancelamento exigido pelo SDK. O navegador não deve acessar o pinpad diretamente nem receber dados de cartão. Validar suporte específico a Linux e à arquitetura do pacote atual; não presumir compatibilidade. |
| **SmartPOS com aplicativo/SDK homologado** | Possível apenas se a operadora suportar app de integração naquele terminal. Esforço maior. | Pode exigir aplicativo nativo homologado no próprio terminal; uma página Flask/JavaScript não substitui o SDK. Comunicação e identidade do terminal precisam ser autenticadas. A solução depende do modelo, versão e política de distribuição do fabricante. |
| **Maquininha convencional, digitada manualmente** | Viável somente para registro/conciliação posterior, não como confirmação automática no balcão. | Um recibo em papel ou extrato posterior não prova ao sistema, em tempo real, que a cobrança corresponde à venda. A tela deve manter o pagamento como manual/não verificado até uma ação explicitamente definida; nunca declarar aprovação automática. |

**Recomendação:** escolher um único provedor e um único tipo de terminal para piloto. Não tentar suportar Point, Stone, PagBank, Rede ou TEF universal de uma só vez. Os nomes e links do arquivo anexado servem como pistas de avaliação, não como confirmação de compatibilidade ou de disponibilidade comercial atual.

## 4. Arquitetura proposta

### 4.1 Componentes

1. **PDV/servidor Flask:** calcula o total, cria a tentativa com identificador estável, controla estados, valida a resposta e finaliza a venda uma vez.
2. **Adaptador de provedor:** encapsula API/SDK específico (por exemplo, criar ordem, consultar ordem, cancelar, solicitar estorno e interpretar eventos). O restante do ERP não deve depender dos nomes/estados exclusivos de uma operadora.
3. **Agente local, se exigido por TEF/USB:** serviço separado no computador do operador, autenticado, que recebe comandos pendentes do servidor, controla o terminal e devolve o resultado. Deve gravar a etapa e referência localmente para retomar após reinício.
4. **Webhook inbox ou consulta de saída:** para POS/API remotos. Webhook público deve verificar autenticidade pelo método oficial, persistir o evento e responder rapidamente; quando o servidor da loja for inacessível externamente, ele deve buscar eventos por canal de saída autenticado ou usar um relay dedicado.
5. **Financeiro de adquirentes:** registra valores brutos, taxas, parcelas/agenda, repasses, antecipações, estornos/chargebacks e conciliação com extratos. Não reutilizar `contas_receber` de crediário do cliente para representar esses valores.
6. **Tela operacional:** mostra “aguardando cliente”, “verificando”, “aprovado”, “recusado”, “cancelamento em andamento” ou “necessita conferência”; a interface nunca transforma timeout em sucesso ou recusa sem prova.

### 4.2 Entidades de dados sugeridas

Criar migração SQLite versionada e aditiva; não editar migrações já aplicadas. Nomes finais devem ser escolhidos no desenho técnico.

- **Terminal/meio habilitado:** loja/terminal/caixa, provedor, identificador externo, modalidade (API remota, TEF, SmartPOS), meios habilitados, ambiente teste/produção e estado de provisionamento. Segredos ficam fora do banco de aplicação ou criptografados/gerenciados por mecanismo apropriado, nunca em JavaScript.
- **Tentativa de pagamento:** UUID próprio, venda/rascunho associado, terminal, valor em centavos, moeda, forma efetivamente solicitada, parcelas, provedor, chave de idempotência, ID externo, NSU/ref externa quando existir, estado e timestamps. Índices únicos devem impedir repetir a mesma intenção de cobrança.
- **Eventos de pagamento:** origem/conta, ID único do evento, referência da tentativa, estado recebido, instante e data de processamento. Eventos repetidos não repetem venda nem estoque. Guardar somente os campos necessários e permitidos; evitar armazenar payload sensível integral.
- **Reservas/itens:** vínculo da tentativa aos itens e quantidades congeladas, com regra de expiração e liberação; impedir que outra venda consuma o saldo enquanto a cobrança está indeterminada.
- **Recebíveis e repasses:** agenda bruta por operadora/parcela, taxas e ajustes identificados, líquido esperado, datas prevista/efetiva, conta de destino, referência externa e estado de conciliação. A entrada bancária concilia o recebível; não cria uma segunda venda.
- **Estorno/cancelamento:** operação própria relacionada à autorização original, chave idempotente, valor solicitado/confirmado, motivo, operador/autorizador, estado e referências externas. Não marcar como estornado antes de confirmação verificável.

Para dinheiro, o fluxo atual pode ser preservado. Para novas entidades monetárias, preferir centavos inteiros e restrições de unicidade/estado; qualquer migração dos dados legados deve ser explícita e testada, sem conversão implícita de todo o banco.

### 4.3 Estados recomendados

Manter estado interno neutro e mapear nele os estados específicos de cada operadora:

`CRIADA → AGUARDANDO_CLIENTE → EM_VERIFICACAO → APROVADA | RECUSADA | EXPIRADA`

Cancelamento e estorno devem ser ciclos separados: `CANCELAMENTO_PENDENTE → CANCELADA` ou `ESTORNO_SOLICITADO → ESTORNADO | ESTORNO_FALHOU`. Timeout de chamada ou perda de rede produz `EM_VERIFICACAO/RESULTADO_DESCONHECIDO`, não `APROVADA` nem `RECUSADA`. Estados atrasados não podem regredir uma tentativa já confirmada.

## 5. Fluxo de ponta a ponta

1. O operador monta a venda; o servidor valida produtos, preços, descontos, estoque e permissão. O total fica congelado para aquela tentativa.
2. O servidor grava uma tentativa pendente com UUID/chave idempotente, dados mínimos do pedido e reserva de estoque conforme política aprovada. A gravação local termina antes de qualquer chamada de rede.
3. O adaptador cria a ordem no provedor, ou coloca comando para o agente TEF. Toda repetição usa a mesma referência e a mesma chave, conforme a documentação oficial do fornecedor.
4. O operador acompanha o estado. “Solicitação recebida” ou “ordem exibida na maquininha” não é aprovação. O caixa aguarda evento autenticado ou consulta da ordem original.
5. O sistema verifica autenticidade, conta/estabelecimento, terminal, moeda, valor, estado final e forma efetivamente paga. Divergência de valor/conta/terminal vai para análise e não finaliza automaticamente.
6. Após aprovação verificável, uma transação SQLite curta finaliza a venda, grava o pagamento, baixa estoque e Kardex exatamente uma vez e cria o recebível correspondente. A restrição única da tentativa impede duplicidade.
7. Se a autorização ocorreu externamente e a gravação local falhou, a tentativa fica recuperável. Repetir somente a gravação local após consultar a referência; não cobrar de novo.
8. Se o usuário cancelar antes da aprovação, solicitar cancelamento e aguardar confirmação antes de liberar reserva ou permitir nova cobrança. Se o pagamento foi aprovado, usar estorno ligado à autorização original.
9. O financeiro acompanha recebíveis e repasses separadamente da venda: concilia valor bruto, taxa, antecipação, líquido, data e extrato. Diferenças/chargebacks viram ocorrências auditáveis.
10. Reimprimir recibo ou comprovante consulta a tentativa existente; nunca inicia uma nova cobrança.

## 6. Conectividade, fila offline e hospedagem

A atual fila local foi desenhada para sincronizar venda idempotente com o servidor. Uma cobrança eletrônica é um efeito externo e requer um protocolo adicional.

- **Servidor na loja/LAN:** chamadas de saída HTTPS ao provedor podem funcionar sem abrir porta pública. Se o produto exigir webhook, escolher entre um relay público mínimo e autenticado que armazena eventos para a loja buscar, ou consulta ativa do status. Não expor diretamente o SQLite nem abrir acesso genérico ao servidor local.
- **Servidor na VPS:** pode receber webhook HTTPS se houver domínio, TLS, autenticação/verificação oficial e armazenamento durável. A aplicação do caixa continua acompanhando o estado pelo servidor.
- **POS em 4G:** pode receber ordem pelo serviço da operadora, mas isso não garante que o servidor LAN consiga receber a confirmação. Recuperar pelo ID original quando a conectividade voltar.
- **Servidor PDV indisponível:** por padrão recomendado, não iniciar nova cobrança integrada sem tentativa registrada/servidor disponível. Se o terminal concluir algo enquanto o servidor está offline, não criar venda automática nem repetir cobrança; reconciliar a referência original quando reconectar. Política alternativa exige aprovação expressa e fluxo de pendência manual.
- **Cliente PDV:** não armazenar credenciais do provedor no browser/localStorage nem enviar PAN, CVV, senha de cartão ou PIN ao Flask. O agente deve ter identidade e escopo por terminal.

## 7. Financeiro: o que registrar e o que não confundir

- **Venda bruta:** valor dos itens após descontos aceitos; permanece uma venda, independentemente do calendário de repasses.
- **Cartão:** cria recebível contra a operadora por agenda/parcela, bruto e data prevista. Taxa e antecipação são despesas/ajustes identificados; líquido deve conferir com o extrato.
- **Pix:** registrar a referência da cobrança e a conta/carteira em que o crédito ocorreu. Transferência posterior para banco é transferência entre contas, não uma segunda venda.
- **Repasse:** baixa recebível contra o valor efetivamente depositado, com taxa, diferenças e data real. Um webhook “pago” não é o mesmo evento que o repasse bancário.
- **Chargeback/contestação:** ocorrência ligada à venda e pagamento original; não implica devolução física do produto.
- **Dinheiro:** continua seguindo o fluxo atual de caixa; a futura sessão de caixa definirá valores esperados/contados e movimentações.

## 8. Roteiro de implementação por etapas

### Etapa 0 — Descoberta e decisão de escopo

Coletar marca/modelo/versão de cada terminal, sistema operacional do caixa, arquitetura do servidor (LAN ou VPS), qualidade de internet, conta de recebimento, provedor contratado, meios/parcelas, documentação e ambiente sandbox. Confirmar se o contrato habilita ordens ligadas ao terminal, notificações, consulta, cancelamento, estorno, comprovante e suporte/homologação. **Saída:** matriz de compatibilidade assinada pelo responsável e escolha de um único caminho para o piloto.

**Gate:** sem produto/hardware/contrato confirmados, manter o endpoint desabilitado e não comprar adaptador/cabo com base apenas em aparência física.

### Etapa 1 — Definir regra comercial e de estoque

Aprovar quando a venda fica concluída, quando o estoque é reservado/baixado/liberado, o tratamento de timeout, pagamento tardio, recusa, desistência, operação offline, pagamento dividido, parcelas, valor divergente, cancelamento e estorno parcial/integral. Decidir como a sessão de caixa participa do pagamento. **Saída:** máquina de estados e cenários de aceite aprovados.

### Etapa 2 — Desenhar persistência e recuperação

Criar migração aditiva para tentativas, eventos, reservas e repasses; definir chaves únicas e índices. Preparar backup/restore e migração de bancos existentes. Fazer a operação idempotente em concorrência e reinício. Nunca manter `BEGIN IMMEDIATE` aberto esperando ação no terminal ou resposta de rede.

### Etapa 3 — Contratos internos e testes sem hardware

Definir interface neutra do adaptador (criar, consultar, cancelar, estornar, comprovante). Implementar estado persistente e testes determinísticos de timeout, repetição, webhook repetido/fora de ordem, reinício e falha SQLite. Qualquer simulador de provedor deve ficar restrito a testes/sandbox claramente rotulados e jamais responder “aprovado” na rota de produção.

### Etapa 4 — Implementar um único conector

Desenvolver o adaptador conforme a escolha: API remota, TEF local ou SmartPOS. Guardar segredos pelo mecanismo apropriado; verificar assinatura/autenticidade e consultar o provedor antes de aceitar estado final. Para TEF, validar sequência obrigatória de confirmação e comportamento de impressão/reinício. **Saída:** testes do fornecedor e evidências de homologação daquele modelo específico.

### Etapa 5 — Finalização segura no PDV

Integrar a confirmação verificada ao serviço de venda e estoque existente. Impor unicidade para finalização, liberar reserva apenas em condição definida, preservar checkout em dinheiro e adicionar estados operacionais claros. Tratar perda de resposta sem reenvio cego. Testar dois caixas simultâneos.

### Etapa 6 — Recebíveis, repasses e conciliação

Criar agenda de recebíveis, importar/receber extrato ou API oficial, associar taxas/antecipação/parcelas e diferenças por referência. Relatórios devem reconciliar venda bruta, taxas, líquido e entrada bancária sem duplicar venda ou título. Revisar permissões de gerente/financeiro e trilha de auditoria.

### Etapa 7 — Piloto controlado

Instalar em um terminal e ambiente de teste/produção homologado, comparar uma venda, uma recusa, uma desistência, uma aprovação com perda de rede, uma repetição, um estorno e um repasse com referências/extratos do provedor. Só ampliar após fechar discrepâncias, verificar impressão, reimpressão, rede e reinício.

### Etapa 8 — Liberação gradual e suporte

Habilitar por terminal/provedor, manter desligamento remoto seguro, métricas sem dados de cartão, rotina de conciliação de pendências e procedimento de suporte. Publicar matriz de hardware/firmware/OS homologados; não declarar “maquininha conectada” apenas porque o processo local está ativo.

## 9. Testes e critérios de aceite antes de qualquer loja

- Aprovação, recusa, expiração, cancelamento pendente/confirmado, estorno parcial/integral e timeout com resultado desconhecido.
- Mesmo idempotency key após reinício; evento duplicado e evento fora de ordem; duas cobranças concorrentes em caixas diferentes.
- Perda de internet antes, durante e depois de a maquininha aprovar; cabo USB/serviço TEF interrompido; falha de impressão; queda do servidor antes/depois do commit.
- Conferência de estabelecimento, terminal, valor, moeda, parcelas e meio; divergência de valor nunca finaliza sem tratamento.
- Uma venda, uma baixa de estoque/Kardex, um pagamento e uma agenda de recebíveis por autorização confirmada; nenhuma venda/pagamento parcial se a transação local falhar.
- Segredos não aparecem em frontend, configuração distribuída, logs ou testes gravados; nenhuma coleta de dados completos de cartão, CVV, senha ou PIN.
- Repasse líquido conciliado com bruto, taxas, antecipação, chargeback e extrato. Reimpressão e reconciliação não iniciam nova cobrança.
- Homologação documentada por provedor + modelo + firmware + sistema operacional + modalidade de conexão.

## 10. Decisões ainda necessárias do responsável

1. Qual provedor/operadora e produto estão disponíveis na loja? Point, Stone, PagBank, Rede, TEF credenciado ou outro? Quais meios: crédito, débito, Pix, voucher, parcelado?
2. Quais modelos/versões de máquinas, terminais, pinpads e sistemas operacionais existem? Há contrato/API/SDK e sandbox?
3. O servidor ficará na LAN ou numa VPS? O local tem internet estável? A loja aceita depender de um relay público para webhooks?
4. Venda offline eletrônica deve ser proibida (recomendação mais segura) ou existe necessidade de operação manual com conciliação posterior?
5. Como sessão de caixa por terminal/operador precisa afetar tentativas, pagamentos recebidos e pendências de sincronização?
6. Quando o sistema pode baixar estoque e considerar a venda concluída? Que autorização/permissão será necessária para cancelamento/estorno?
7. O financeiro deve acompanhar bruto/parcelas/fees/antecipações por recebível, ou o escopo inicial fica limitado ao estado do pagamento no PDV?
8. Qual comprovante a loja quer imprimir/entregar e qual impressora está instalada? O comprovante da operadora pode permanecer na própria maquininha?

Até essas respostas, a decisão recomendada é manter pagamentos eletrônicos indisponíveis no checkout, deixar a rota `NAO_CONFIGURADO`, preservar o fluxo de dinheiro e avançar apenas em desenho/testes sem efeitos financeiros reais.

## 11. Fora do escopo desta análise

- Implementar qualquer API/SDK de adquirente, instalar driver, alterar código do PDV/ERP ou habilitar cobrança.
- Escolher fornecedor ou declarar compatibilidade de máquina sem modelo, contrato e homologação.
- Emitir ou integrar NFC-e/NF-e ou qualquer API fiscal. Essa integração continuará separada e depende de pedido explícito futuro.
- Guardar dados de cartão, CVV, PIN ou senha no sistema.

## Referência

- Arquivo fornecido: `Integracao_Maquininhas_PDV_Financeiro.md`, especificação de integração desenvolvida para outro sistema. Seus exemplos de Mercado Pago, Stone, PagBank, Rede e CliSiTef foram usados como possibilidades mencionadas no próprio material, sem verificação de elegibilidade ou documentação atual nesta análise. Confirmar links e requisitos oficiais para o produto/modelo escolhido antes de iniciar desenvolvimento.

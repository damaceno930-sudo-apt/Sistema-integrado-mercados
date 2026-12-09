# Sistema Integrado Mercados (Código Fonte)

Arquitetura 100% offline-first em rede local (LAN) com Python, Flask e SQLite 3 (WAL + Foreign Keys).

## Testes e instalação no Linux

```bash
PYTHONPATH=. python3 -m unittest discover -s tests -p "test_*.py" -v
./scripts/build_deb.sh
sudo dpkg -i dist/sistema-integrado-mercados_1.2.1_*.deb
```

O build remove somente sua área temporária (`build/deb_pkg`) e substitui o `.deb` da mesma versão; não limpa os demais arquivos de `dist`. O pacote instala `mercado-cliente-pdv.service`, que inicia o cliente com o usuário de sistema `sistema-pdv` e mantém configuração/fila em `/var/lib/sistema-integrado-pdv`. A instalação e o upgrade não apagam essa pasta nem `/etc/default/sistema-integrado-pdv`. A página do caixa é local e deve ser aberta no navegador do terminal em `http://127.0.0.1:8081`; o serviço não abre navegador nem configura modo kiosk.

Depois de instalar, configure o servidor e o identificador em `/var/lib/sistema-integrado-pdv/.config/sistema-integrado-pdv/config_pdv.json`. Configure a senha da conta terminal no arquivo root-only `/etc/default/sistema-integrado-pdv` como `PDV_SENHA_TERMINAL=...` e reinicie o serviço com `sudo systemctl restart mercado-cliente-pdv`. O cliente ainda aceita `senha_terminal` no JSON por compatibilidade, mas registre-a por variável de ambiente para evitar mantê-la em texto claro nesse arquivo. O token de sessão do servidor permanece apenas em memória.

Logs do serviço: `journalctl -u mercado-cliente-pdv`. Para parar e iniciar, use `sudo systemctl stop mercado-cliente-pdv` e `sudo systemctl start mercado-cliente-pdv`. A remoção do pacote para o serviço, mas mantém a configuração e a fila; remova-as manualmente somente se não precisar mais recuperar vendas pendentes/recusadas. O serviço local escuta apenas em loopback. HTTP para o servidor LAN continua configurável por compatibilidade; use HTTPS com certificado confiável para operação em redes não isoladas e valide essa configuração no ambiente real.

## Migrações SQLite

`database/schema.sql` é o bootstrap das tabelas legadas. Alterações posteriores do banco devem ser arquivos sequenciais `database/migrations/NNNN_descricao.sql`. O `DatabaseManager` aplica cada arquivo sob `BEGIN IMMEDIATE`, registra nome e checksum em `schema_migrations` na mesma transação e recusa inicialização se uma migração já aplicada tiver sido editada. Após restaurar um backup, a aplicação reaplica o bootstrap e as migrações pendentes; o teste de restauração deve permanecer parte da suíte. Não edite migrações já aplicadas: crie uma nova versão aditiva.

## Login e permissões (1.1.0)

Toda rota `/api/*` exige login, exceto `GET /api/status`, `POST /api/login` e a tela `/pdv`.

1. **Primeiro uso (banco sem usuários):** crie o administrador, sem login (só funciona uma vez):
   `POST /api/config/usuarios` com `{"nome","login","senha","perfil":"ADMIN","pin_gerente"}`.
2. **Login:** `POST /api/login` com `{"login","senha","terminal_id"}` devolve `token`. Envie nas demais rotas:
   `Authorization: Bearer <token>`. A sessão vale até 12 h e expira após 4 h sem uso.
   5 senhas erradas seguidas bloqueiam aquele login por 15 minutos.
3. `GET /api/eu` mostra o usuário e as permissões; `POST /api/logout` encerra; `POST /api/minha-senha`
   troca a senha (mín. 6 caracteres; encerra as outras sessões).
4. Cada rota exige a permissão da lista em `servidor_lan/app.py` (`PERMISSAO_POR_ENDPOINT`).
   Rota que não estiver listada é negada por padrão.
5. **PDV:** em `config_pdv.json` preencha `usuario_terminal` (conta com `PDV_VENDA`) e `terminal_id`. No pacote Linux, a senha deve ser provisionada por `PDV_SENHA_TERMINAL` em `/etc/default/sistema-integrado-pdv`; instalações antigas ainda podem usar `senha_terminal` no JSON. Sem credenciais válidas, a fila permanece no terminal e sincroniza após corrigir o acesso.

## Identidade visual e telas (1.2.1)

Telas novas (todas servidas pelo próprio servidor, sem internet e sem CDN):

| Endereço | Tela |
|---|---|
| `/login` | Entrada com usuário e senha |
| `/erp` (e `/`) | Área de Trabalho (retaguarda): painel do dia, atalhos e estoque crítico |
| `/pdv` | PDV Frente de Loja no navegador (`/pdv?terminal=CAIXA-02` muda o nome do caixa) |

O cliente PDV (`mercado-pdv`) abre a mesma tela do PDV e usa a sessão do terminal.

**Tema:** `static/css/identidade.css` concentra as cores do manual (variáveis `--azul-marinho`, `--verde-esmeralda`,
`--verde-menta`, `--verde-suave`, `--branco-gelo`...). Para trocar uma cor, mude só a variável. O logotipo está em
`static/img/logo-icone.svg` (recriado a partir da descrição do manual): para usar o arquivo oficial, substitua esse arquivo
mantendo o nome.

**PDV — como funciona o leitor**
- `7891000100103` + Enter: 1 unidade. `3*7891000100103` ou **F3**: multiplica o próximo item.
- Etiqueta de balança (13 dígitos, prefixo 2): `2` + código(6) + valor em centavos(5) + dígito. O peso é o valor da etiqueta
  dividido pelo preço por kg. Se a sua balança usa outro desenho, ajuste `LAYOUT_BALANCA` em `static/js/nucleo.js`.
- **F2** consulta preço (código ou parte do nome) sem mexer na venda; **F4** cancela item; **F5** CPF na nota (validado);
  **F8** cancela a venda; **F10** pagamento em dinheiro com troco. A finalização é registrada em `POST /api/pdv/finalizar`: o servidor recalcula os preços, valida o limite de desconto do vendedor vinculado ao usuário, bloqueia estoque insuficiente e grava venda, itens, pagamento e baixa no Kardex em uma única transação. Reenvios com o mesmo `uuid_local` não duplicam a venda. Nesta versão, somente dinheiro está habilitado; PIX, débito e crédito continuam indisponíveis até integração real.
- Bip agudo ao ler, grave no erro. O campo do leitor mantém o foco o tempo todo.

**Gaveta de dinheiro via impressora (experimental, desativada por padrão):** o cliente local pode enviar um pulso ESC/POS `ESC p` para cada linha de pagamento após a venda ser concluída no servidor ou aceita na fila offline. A configuração fica no objeto `gaveta` de `config_pdv.json`; por segurança, mantenha `"ativa": false` até confirmar no manual do modelo da impressora a compatibilidade ESC/POS, pino e duração do pulso, e validar a conexão real da gaveta. Exemplo somente após essa confirmação:

```json
"gaveta": {
  "ativa": true,
  "modo": "tcp_raw",
  "host": "192.168.1.50",
  "porta": 9100,
  "pino": 0,
  "pulso_ligado_ms": 100,
  "pulso_desligado_ms": 100,
  "timeout_seg": 2
}
```

Também existe `"modo": "device_raw"` para dispositivo de impressora USB Linux em `/dev/usb/lpN`. Impressoras USB sem esse dispositivo podem exigir driver ou fila CUPS, não suportados pelo acionador atual. O PDV registra uma tentativa por linha de pagamento com chave determinística derivada do UUID da venda; reenvios não repetem o pulso. Em timeout não há repetição automática e o estado é `RESULTADO_DESCONHECIDO`. A resposta `COMANDO_ENVIADO` confirma apenas o envio do pulso, nunca a abertura física. Não houve homologação de impressora/gaveta.

O campo `valor_recebido_dinheiro` é registrado no payload e validado para ser igual ao total da venda mais o troco. O pagamento contabilizado no caixa permanece o total líquido da venda; a quantia entregue não é somada novamente ao caixa.

**Segurança das telas:** nada de script ou estilo dentro das páginas; o servidor envia uma política (CSP) que só aceita
arquivos do próprio servidor. Textos vindos do banco (nome de produto etc.) entram na tela como texto, nunca como HTML.

**Permissão nova:** `RELATORIOS_VER` (painel gerencial). ADMIN e GERENTE têm por padrão.

**Testes:** `python3 -m unittest discover -s tests` (inclui testes no navegador, se houver Chromium + Playwright, e testes do
núcleo em Node, se houver `node`; sem eles, esses testes são pulados).

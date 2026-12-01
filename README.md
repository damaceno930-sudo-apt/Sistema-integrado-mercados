# Sistema Integrado Mercados (Código Fonte)

Arquitetura 100% offline-first em rede local (LAN) com Python, Flask e SQLite 3 (WAL + Foreign Keys).

## Como rodar os testes e gerar o pacote .deb no Linux

```bash
PYTHONPATH=. python3 -m unittest discover -s tests -p "test_*.py" -v
./scripts/build_deb.sh
sudo dpkg -i dist/sistema-integrado-mercados_1.2.1_*.deb
```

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
5. **PDV:** em `config_pdv.json` preencha `usuario_terminal` e `senha_terminal` (usuário com `PDV_VENDA`).
   Sem isso, as vendas ficam na fila local até o terminal conseguir entrar.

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

**Segurança das telas:** nada de script ou estilo dentro das páginas; o servidor envia uma política (CSP) que só aceita
arquivos do próprio servidor. Textos vindos do banco (nome de produto etc.) entram na tela como texto, nunca como HTML.

**Permissão nova:** `RELATORIOS_VER` (painel gerencial). ADMIN e GERENTE têm por padrão.

**Testes:** `python3 -m unittest discover -s tests` (inclui testes no navegador, se houver Chromium + Playwright, e testes do
núcleo em Node, se houver `node`; sem eles, esses testes são pulados).

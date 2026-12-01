# Sistema Integrado Mercados 1.2.0 — identidade visual integrada

Parte da 1.1.0 (login e permissões). Código: `sistema_integrado_mercados_codigo_fonte_1.2.0.zip`; diferenças:
`identidade_visual_1.1.0_para_1.2.0.patch`; pacote de teste: `sistema-integrado-mercados_1.2.0_amd64.deb`;
prévias das telas em `previas/`. Como usar: seção "Identidade visual e telas" do README, dentro do zip.

## Testes
93 testes OK (58 da 1.1.0 + 35 novos), incluindo 8 no navegador (Chromium) operando as telas como o caixa.

## O que foi feito
1. **Tema único** (`static/css/identidade.css`): cores exatas do manual como variáveis; só modo claro; algarismos tabulares e fonte monoespaçada nos códigos e valores; sem fontes nem recursos externos (funciona offline).
2. **Logotipo** recriado em SVG (carrinho azul marinho + seta verde esmeralda) e assinatura "SISTEMA INTEGRADO / MERCADOS / Gestão Completa para Seu Supermercado".
3. **Tela de login** (`/login`) e **Área de Trabalho do ERP** (`/erp`): barra lateral e cabeçalho azul marinho, módulos do manual, indicadores (vendas do dia, cupons, ticket médio), atalhos F1–F4 e estoque crítico com dados reais.
4. **PDV Frente de Loja refeito** conforme a seção 5 e 6 do manual: leitor sempre em foco com borda verde esmeralda; leitura direta; multiplicador `3*EAN` e F3; etiqueta de balança (prefixo 2); linha ativa em verde suave; visor do total em verde menta sobre fundo escuro; F2 consulta, F4 cancela item, F5 CPF (validado), F8 cancela venda, F10 pagamento em dinheiro com troco; bip de acerto e de erro.
5. **Contraste conferido por teste** (WCAG AA) para todos os pares de cores do manual.
6. **Novos serviços:** `GET /api/produtos/consulta` (EAN, código, balança ou nome), `GET /api/painel/resumo`; permissão nova `RELATORIOS_VER`.
7. **Segurança das páginas:** sem script/estilo dentro do HTML, política CSP que só aceita arquivos do próprio servidor, textos do banco entram como texto (teste com nome de produto contendo HTML), destino do login só interno, F5 não recarrega o PDV no meio da venda.
8. Sessão vencida no PDV (navegador): pede a senha numa janela e **mantém a venda**.
9. Corrigida uma inconsistência: permissões criadas depois do usuário davam resultados diferentes em `/api/eu` e na checagem para GERENTE.

## Onde fiz uma interpretação (confirme)
- **Logotipo:** recriei a partir da descrição. Para usar o arquivo oficial, substitua `static/img/logo-icone.svg` mantendo o nome.
- **Layout da etiqueta de balança:** o manual não define as posições. Usei `2` + código(6) + valor em centavos(5) + dígito. Se a sua balança for diferente, ajuste `LAYOUT_BALANCA` em `static/js/nucleo.js`.
- **Visor do total:** o manual diz "verde menta sobre fundo escuro com texto escuro"; usei dígitos menta sobre fundo escuro (#0F172A) e texto escuro (#0F172A) sobre o botão menta F10.
- **Versão exibida:** o manual mostra "v2.6"; as telas mostram a versão do pacote (1.2.0).
- Acrescentei dois tons que o manual não tem: verde escuro `#00694F` só para texto de sucesso sobre fundo claro (o #008767 dá 4,3:1 sobre o branco gelo) e um vermelho para erros.

## O que NÃO está ativo (e por quê)
- **Finalizar a venda:** a rota `POST /api/pdv/finalizar` ainda não existe no servidor. O PDV avisa "venda NÃO registrada" e mantém a venda na tela (no cliente PDV a venda vai para a fila local).
- **PIX, débito e crédito:** aparecem como "em breve" (o TEF/PIX do sistema ainda é simulado; não mostro aprovação falsa).
- **Módulos "em breve" no ERP:** Produtos, Estoque, Notas XML, Financeiro, Fiscal e Relatórios ainda não têm tela; ficam desativados.
- **Do manual, não exibidos por não serem verdadeiros hoje:** "NFC-e online", "Leitor USB: pronto" e "Impressora térmica: conectada" (o navegador não detecta leitor USB e não há NFC-e nem impressão).
- Cancelamento de item/venda não pede autorização de supervisor (o manual não prevê).

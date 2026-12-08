# Loja API: regras para agentes

API HTTP de uma loja pequena em Node 22, sem dependências: produtos, carrinho, pedidos e prazo de entrega.

- Código e mensagens em português, como o que já existe. `src/app.js` exporta `createHandler({ token })`, que os
  testes usam; não mude essa assinatura.
- Testes em `test/` com `node --test` (`npm test`). Correção de defeito vem com o teste que o reproduz.
- O contrato da API fica no VVPost, em `vvpost/connectors/loja.connector.vvpost.json` (endpoints, exemplos com schema e
  cenários). Mudou o comportamento de uma rota: atualize a descrição, os exemplos e os cenários dela.
- Valores em reais com duas casas; datas em `AAAA-MM-DD`, sem fuso.

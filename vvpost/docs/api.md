## A API do orquestrador (contrato no VVPost)

O orquestrador é headless: tudo o que o painel ou o plugin do VVPost fazem passa pela API dele, na porta 8090. O
contrato dessa API mora em `vvpost/`, em Open Backend (`.obk`): o conector `vvbuilder` com um endpoint por rota, o
ambiente `local` e os cenários que rodam contra o orquestrador.

A fonte é o código. `python scripts/openapi.py` grava a spec do FastAPI em `vvpost/openapi/vvbuilder.json`, só com as
rotas do motor (as das extensões ficam fora, para a spec ser a mesma no vvbuilder-community). O id de cada endpoint é o
nome da função da rota; o texto da função vira a descrição. Mudou uma rota: rode o script e `vvpost sync --workspace
vvpost`, que aplica a spec no conector e mantém os cenários, os exemplos e esta documentação.

`python scripts/contrato.py` é o gate: confere que a spec e o conector estão em dia e que o workspace passa no lint,
sobe o orquestrador num Postgres vazio e roda os cenários e os fluxos (`vvpost run --env local`). Precisa de
`DATABASE_URL` e de `VVPOST_CLI` (o `out/main/cli.js` do vvpost-community). O CI roda o mesmo.

Os cenários cobrem o que o plugin usa primeiro: a lista paginada das execuções, o estado, a configuração, o uso, a
esteira, os repositórios e projetos, e os erros de entrada (422) e de recurso que não existe (404).

{{> endpoint vvbuilder/page_jobs}}

{{> endpoint vvbuilder/state}}

{{> endpoint vvbuilder/get_settings}}

{{> endpoint vvbuilder/add_repo}}

O fluxo do cliente cadastra, lê e remove um cliente, e confere que depois do DELETE ele some:

{{> flows}}

# VVBuilder Community: regras para agentes

O motor aberto do VVBuilder: `orchestrator/` (FastAPI + LangGraph, Python) e `worker/` (Python stdlib, sandbox Docker
por job). O README tem o fluxo e como subir; `vvpost/docs/` tem como cada parte funciona.

## Como trabalhar

- Código, mensagens e documentação em português, como o que já existe.
- Arquivo `.py` tem no máximo 40 KB, e o README no máximo 15 KB (`worker/tests/test_forma_do_vvbuilder.py`).
- O motor não importa extensão: o que é de uma operação específica entra por `orchestrator/app/extensoes.py` e
  `worker/vvbuilder_worker/extensoes.py`.
- Variável de ambiente nova entra em `orchestrator/app/config.py` (ou `worker/vvbuilder_worker/config.py`) e no
  `docker-compose.local.yml`; a página `vvpost/docs/variaveis.md` sai de `python3 scripts/variaveis.py`.
- Toda mudança de comportamento ganha teste. Bug: primeiro o teste que reproduz.
- Nunca comite segredos, chaves ou dados de clientes.

## Testes

```bash
docker run -d --name pgt -e POSTGRES_USER=vvbuilder -e POSTGRES_PASSWORD=vvbuilder -p 5432:5432 pgvector/pgvector:pg16-trixie
export VVBUILDER_TEST_DB=postgresql://vvbuilder:vvbuilder@localhost:5432/vvbuilder DATABASE_URL=$VVBUILDER_TEST_DB
cd orchestrator && python3 -m unittest discover tests && cd ../worker && python3 -m unittest discover tests
```

## Documentação

O README, este arquivo e as páginas saem do projeto VVPost em `vvpost/` (`vvpost docs files --workspace vvpost`). Edite a
fonte em `vvpost/docs/repo/`, não o arquivo gerado. O CI regenera e confere.

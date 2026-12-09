# VVBuilder Community

Uma esteira de entrega para CLIs de agente (Claude Code, Codex, Gemini CLI, OpenCode). Uma issue vira PR passando por
plano, código, gates do VVPost com auto-correção, evidências, revisão independente, score de confiança e aprovação
humana. Tudo roda na sua máquina, com o [VVPost Community](https://github.com/victorverdoodt/vvpost-community) para os
contratos e a documentação.

Este é o motor aberto do VVBuilder (Apache 2.0). A operação em nuvem do VVBuilder (máquinas pareadas, tenant do VVPost
Enterprise e entrega contínua no VVCloud) é uma extensão por cima deste motor, fora deste repositório.

## O fluxo

Planner → Coder → **Gates** ⇄ Fixer → Evidências → **Revisor** → Score → Revisão humana → Entrega (PR)

| Passo | Onde roda | O que faz |
| --- | --- | --- |
| Planner | sandbox do job | Lê o repositório e o contrato no VVPost e escreve o plano, sem mudar arquivos. Pergunta quando falta uma decisão de produto; fecha como "nada a fazer" quando não há mudança. |
| Coder | sandbox do job | Implementa o código, os testes e o contrato no VVPost, e roda os gates antes de terminar. |
| Gates | sandbox do job | `vvpost validate --lint`, a forma do código, os testes do projeto e os cenários do contrato contra a aplicação rodando, pelo CLI do VVPost. |
| Fixer | sandbox do job | Recebe as falhas dos gates e corrige, até N rodadas, sem enfraquecer os testes. |
| Evidências | sandbox do job | O diff, a documentação gerada pelo VVPost e as capturas de tela da rodada que passou. |
| Revisor | sandbox do job, com outra CLI | Um agente que não escreveu o código lê o diff contra a issue. Achado bloqueante volta para o Fixer. |
| Score | orquestrador | Confiança pelos gates, rodadas de correção, tamanho, contrato e achados do Revisor. |
| Revisão | você | Aprovar, recusar, pedir mudança (volta ao Fixer e passa de novo pelos gates) ou assumir o job no terminal (`scripts/assumir.py`: a sua CLI abre com o que os agentes fizeram, e o que você devolver passa pelos gates). |
| Entrega | worker | Commit no branch `vvbuilder/job-<n>` e o PR, com as evidências no corpo. |

O sandbox do job é um contêiner só daquele job, sem chaves e sem internet: a saída passa pelo portão do worker.

## Subir na sua máquina

Pré-requisito: Docker (ou Rancher Desktop no modo dockerd). As imagens do orquestrador e do worker saem prontas no
`ghcr.io` a cada versão.

O caminho mais curto é pelo VVPost: instale o plugin **VVBuilder** e clique em **Subir** na página dele. O VVPost acha o
Docker, gera o `.env`, sobe o Compose da versão que o plugin fixa e cria o conector, sem clonar este repositório.
No terminal:

```bash
./setup.sh --local                                   # gera o .env com as chaves locais
docker compose -f docker-compose.local.yml up -d     # baixa as imagens; --build monta do código
```

Montar do código (`--build`) pede o VVPost Community como pasta irmã (`git clone
https://github.com/victorverdoodt/vvpost-community ../vvpost-community`).

A API fica em `http://localhost:8090`. Ponha a chave de pelo menos um agente no `.env` (`ANTHROPIC_API_KEY`,
`OPENAI_API_KEY`, `GEMINI_API_KEY` ou `CLAUDE_CODE_OAUTH_TOKEN`). O passo a passo está em
[Modo local](vvpost/docs/modo-local.md).

## Peças

| Pasta | O que é |
| --- | --- |
| `orchestrator/` | FastAPI + LangGraph, com o checkpoint e a memória no Postgres (pgvector). Conduz os jobs e guarda o histórico. |
| `worker/` | Executa os passos: um sandbox Docker por job, o portão de saída, os gates e a entrega. |
| `vvpost/` | A documentação deste repositório, escrita no VVPost. O README e as páginas de `vvpost/docs` saem dali. |

## Extensões

O motor não importa a operação de nuvem. `orchestrator/app/extensoes.py` e `worker/vvbuilder_worker/extensoes.py`
guardam os pontos onde uma extensão entra: quem chama a API dos workers, rotas, o que roda ao subir, o deploy depois da
entrega e os passos extras do worker. Sem extensão, o job termina no PR. A explicação de cada ponto está em
[Operação](vvpost/docs/operacao.md).

## Documentação

- [Projeto: como cada parte funciona](vvpost/docs/projeto.md)
- [A esteira em YAML](vvpost/docs/esteira-yaml.md)
- [Agentes](vvpost/docs/agentes.md) e [roteador de modelos](vvpost/docs/roteador.md)
- [Revisor](vvpost/docs/revisor.md)
- [Sandbox dos agentes](vvpost/docs/sandbox.md)
- [O vvbuilder.json do seu repositório](vvpost/docs/vvbuilder-json.md)
- [Variáveis de ambiente](vvpost/docs/variaveis.md)

## Versões

A versão está em `VERSION`. O CI sobe a versão a cada merge na `main` e cria a tag e o release: patch por padrão;
`[minor]` ou `[major]` no título do PR sobem esses números.

## Licença

Apache 2.0: veja [LICENSE](LICENSE) e [NOTICE](NOTICE).

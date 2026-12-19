# VVBuilder Community

O VVBuilder executa tarefas de desenvolvimento na sua máquina. Abra uma conversa no [VVPost](https://github.com/victorverdoodt/vvpost-community), peça uma alteração e confira o diff. Teste uma API com banco e cache em uma prévia local. Quando o trabalho exigir planejamento, revisão e aprovação, continue com uma esteira.

[Conheça o VVBuilder](https://victorverdoodt.github.io/vvpost-community/pt-BR/vvbuilder/) · [Instalação](#no-vvpost) · [Ambientes e segurança](docs/verification.md) · [Versões](https://github.com/victorverdoodt/vvbuilder-community/releases)

Este é o motor aberto do VVBuilder (Apache 2.0). A operação em nuvem do VVBuilder (máquinas pareadas, tenant do VVPost
Enterprise e entrega contínua no VVCloud) é uma extensão por cima deste motor, fora deste repositório.

## Comece pela conversa

1. Abra o projeto no VVPost e instale o plugin VVBuilder. Em **Configuração → Instalação**, escolha uma CLI e configure o acesso. Também é possível conectar um agente externo pelo MCP em modo relay.
2. Peça uma mudança pequena, por exemplo “Adicione paginação em GET /tickets e cubra o limite com um teste”. O chat identifica quem responde e mantém o histórico do trabalho.
3. Em **Verificações**, rode os testes, solicite uma revisão ou confira a segurança. Em **Ambiente**, abra a prévia, consulte os logs e interrompa os serviços quando terminar.
4. Confira o diff no painel Git. Aplique as mudanças ou use **Continuar com esteira** para coordenar a entrega.

No relay, o agente precisa consultar a fila. Uma mensagem na fila ainda aguarda leitura. Para manter o atendimento, agende consultas periódicas no cliente MCP.

## Quando usar a esteira

Escolha um agente por etapa, vincule skills Markdown do projeto e defina ferramentas e aprovações. Os controles de segurança são opcionais. Quando exigidos, um scanner indisponível impede a entrega. A correção pode usar outro agente e exigir sua autorização. Os controles são repetidos no commit enviado.

![Esteira no VVPost com controles de segurança, ambiente temporário e skill vinculada à correção](docs/assets/esteira-seguranca.png)

### Do pedido à entrega

Planner → Spec → Coder → **Gates** ⇄ Fixer → Evidências → **Revisor** → Score → Revisão humana → Entrega (PR)

| Passo | Onde roda | O que faz |
| --- | --- | --- |
| Planner | sandbox do job | Lê o repositório e o contrato no VVPost e escreve o plano, sem mudar arquivos. Pergunta quando falta uma decisão de produto; fecha como "nada a fazer" quando não há mudança. |
| Spec | sandbox do job | Grava no workspace do VVPost a proposta, os requisitos, o contrato e os cenários, ainda falhando. Mudança só de tela, texto ou refatoração segue direto do plano. |
| Coder | sandbox do job | Implementa o código, os testes e o contrato no VVPost, e roda os gates antes de terminar. |
| Gates | sandbox do job | `vvpost validate --lint`, a forma do código, os testes do projeto e os cenários do contrato contra a aplicação rodando, pelo CLI do VVPost. |
| Fixer | sandbox do job | Recebe as falhas dos gates e corrige, até N rodadas, sem enfraquecer os testes. |
| Evidências | sandbox do job | O diff, a documentação gerada pelo VVPost e as capturas de tela da rodada que passou. |
| Revisor | sandbox do job, com outra CLI | Um agente que não escreveu o código lê o diff contra a issue. Achado bloqueante volta para o Fixer. |
| Score | orquestrador | Confiança pelos gates, rodadas de correção, tamanho, contrato e achados do Revisor. |
| Revisão | você | Aprovar, recusar, pedir mudança (volta ao Fixer e passa de novo pelos gates) ou assumir o job no terminal (`scripts/assumir.py`: a sua CLI abre com o que os agentes fizeram, e o que você devolver passa pelos gates). |
| Entrega | worker | Commit no branch `vvbuilder/job-<n>` e o PR, com as evidências no corpo. |

O sandbox do job é um contêiner só daquele job, sem chaves e sem internet: a saída passa pelo portão do worker.

## No VVPost

O plugin oficial **VVBuilder** do VVPost (em Extensões e Plugins) é a forma mais curta de usar o motor: sobe a pilha na
sua máquina e põe a esteira dentro do app.

- **Balão**: uma conversa por execução, com o que espera você primeiro, o canal em que Planner, Coder, Revisor e Fixer
  conversam ao vivo e a pergunta do Planner com um botão por opção.
- **Revisar no painel Git**: os commits e o diff lado a lado contra a principal, com notas presas à linha que chegam ao
  Fixer; **Assumir no terminal** e **Trazer a branch**.
- **Explorador, barra de status e botão direito**: o que espera você, o que roda e as entregas, e **Pedir ao VVBuilder**
  num arquivo, conector, endpoint, cenário ou fluxo. Os cenários dos gates entram no Histórico do VVPost.
- **Console**: Início, Execuções, Ao vivo, Projetos, Achados, Esteira, Etapas, **Uso e custo** (a mesma aba do painel),
  **Contas e regras** e **Instalação** (Docker ou Rancher Desktop, CLIs com o login da máquina e os kits do worker).
- **Avisos**: um webhook seu (Discord, Slack, ntfy, Telegram ou outro) quando a execução espera você.
- **CLI e MCP**: `vvpost vvbuilder status | pedir | responder | aprovar | contas | cota | simular ...` no terminal e as
  mesmas ações como ferramentas `vvbuilder_*` no MCP do VVPost, com a credencial no VVPost.

O README do plugin, no repositório `vvpost-plugins` (`official/vvpost-vvbuilder`), tem cada tela e a versão que ela pede.

## CLIs, contas e kits

A imagem do worker não traz CLI: cada uma é um **plugin do catálogo do VVPost** (`vvpost-vvbuilder-claude-code`,
`-codex`, `-gemini`, `-opencode` e `-copilot`). Instale as que você usa em **Extensões** e a próxima subida monta o
**kit** delas por cima do worker (`kits/cli-*`: um `kit.json` e um Dockerfile de duas linhas); o worker lê dos
manifestos quais CLIs existem. Uma CLI nova é só um plugin com um kit, sem mexer no worker. O manifesto
declara as formas de entrar da CLI (assinatura, token longo, chave de API, gateway, Bedrock, Vertex, Foundry, BYOK,
provedores do OpenCode): por **login**, com uma pasta por conta montada no job; por **chave**, trocada pelo portão sem o
agente ver; ou **direto**, com os hosts liberados só para aquele job.

No painel, **Contas** mostra um cartão por conta, agrupado pela CLI, com a forma de entrar, as janelas do plano e o que
falta; **Nova conta** é um assistente que segue as formas que a CLI aceita. **Cotas** dizem até quanto a esteira usa de
cada conta ("60%" deixa o resto da janela para você), e **Regras** escolhem o modelo por etapa, nível, repositório ou
cliente, com **Simular** antes de salvar.

Os kits também trazem o ferramental de um tipo de trabalho que a imagem não tem (um render de vídeo, um emulador),
montado por cima do worker e oferecido ao agente pelo MCP `kit`. Detalhes em [Agentes](vvpost/docs/agentes.md).

## Subir na sua máquina

Pré-requisito: Docker (ou Rancher Desktop no modo dockerd). As imagens do orquestrador e do worker saem prontas no
`ghcr.io` a cada versão.

O caminho mais curto é pelo VVPost: instale o plugin **VVBuilder** e clique em **Subir** na aba Instalação. O VVPost
acha o Docker, gera o `.env`, sobe o Compose da versão que o plugin fixa e cria o conector, sem clonar este repositório.
No terminal:

```bash
./setup.sh --local                                   # gera o .env com as chaves locais
docker compose -f docker-compose.local.yml up -d --build   # monta do código, com os kits das cinco CLIs
```

A imagem publicada do worker vem sem CLI; o build do clone monta os kits `kits/cli-*` nela (`VVBUILDER_CLIS` escolhe
quais). Montar do código pede o VVPost Community como pasta irmã (`git clone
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

## Modo local: a esteira numa máquina só, com o VVPost community

Para uma pessoa rodar o VVBuilder no próprio computador, sem o tenant do VVPost Enterprise: o
`docker-compose.local.yml` sobe só o banco, o orquestrador (com o painel) e o worker. Precisa só do Docker: as imagens do
orquestrador e do worker saem prontas no `ghcr.io` a cada versão.

```sh
./setup.sh --local          # cria o .env com as quatro senhas do modo local; as chaves das CLIs são opcionais
docker compose -f docker-compose.local.yml up -d
```

### Pelo VVPost, sem clonar

Com o plugin `vvpost-vvbuilder` (0.8.0 ou mais novo) num VVPost com `vvpost.containers`, a página do VVBuilder faz o
setup: acha o runtime pela API do Docker (Docker Desktop, Docker Engine, Rancher Desktop no modo dockerd, Colima,
OrbStack ou o `DOCKER_HOST`), mostra as imagens e a porta, e **Subir** grava o `.env` com as quatro senhas geradas uma vez,
escolhe outra porta se a 8090 estiver ocupada, lê o grupo do socket do Docker (`DOCKER_GID`) e roda o `docker compose`
do projeto `vvbuilder-local`. Depois, **Ligar o conector** cria o conector `vvbuilder` no workspace aberto. Os arquivos
ficam na pasta de dados do VVPost (`containers/vvbuilder-local/`); as chaves dos agentes podem ir no mesmo `.env` ou no
painel.

O Compose que o plugin leva sai deste repositório a cada versão: `scripts/compose_vvpost.py vX.Y.Z` gera o
`vvbuilder-local.compose.yml` a partir do `docker-compose.local.yml` (imagens fixadas na tag, sem `build`, sem o
GitHub simulado, sem pasta daqui montada e a porta só em `127.0.0.1`), e o workflow `versao` o anexa ao release.
`--manifesto` imprime o bloco `containers` do plugin. Os dois caminhos usam o mesmo nome de projeto, então um
`vvbuilder-local` subido pelo terminal e outro pelo VVPost não ficam de pé juntos.

### Pelo terminal

O `up -d` baixa a `latest` (`ghcr.io/victorverdoodt/vvbuilder-orchestrator` e `vvbuilder-worker`); para fixar uma
versão, `VVBUILDER_VERSAO=v0.3.0` no `.env`. Para montar do código desta pasta (mudança local), use
`up -d --build` com o [vvpost-community](https://github.com/victorverdoodt/vvpost-community) como pasta irmã (ou em
`VVPOST_CORE_DIR` no `.env`): o worker leva o CLI do VVPost.

O painel abre em http://localhost:8090 (`VVBUILDER_PORT` no `.env` para outra porta). Depois: as chaves dos agentes no
`.env` (ou no painel), **Conexões → Conectar GitHub** e o repositório, como na instalação completa.

### O que muda em relação à instalação completa

| | Instalação completa (`docker-compose.yml`) | Modo local (`docker-compose.local.yml`) |
| --- | --- | --- |
| Repositórios | vvbuilder, vvpost-community e vvpost-enterprise | vvbuilder e vvpost-community |
| Serviços | banco, orquestrador, worker, Keycloak, Control Plane, Execution Runner, tenant-setup (Langfuse opcional) | banco, orquestrador, worker |
| Cenários do contrato | no Execution Runner, com os segredos do broker | no CLI do VVPost dentro do sandbox do job (`steps.contract_local`), com os segredos que a rodada gera e os do cofre do VVPost da máquina ([abaixo](#segredos-dos-cenários-pelo-vvpost)) |
| MCP do VVPost para os agentes | entra no tenant: política do agente e trilha de cada chamada | modo restrito, sem tenant |
| Auditoria central | trilha encadeada por hash no Control Plane | não há; o painel guarda os passos e os logs |
| Sandbox dos agentes | um contêiner por job, sem chaves e sem internet, saída pelo portão do worker | o mesmo |
| Kits (PS1, vídeo) | não vêm na imagem | o mesmo |

O worker do modo local é construído com `ENTERPRISE=nao` (o estágio do módulo Enterprise fica vazio e o
`VVPOST_ENTERPRISE_MODULE` vai vazio) e roda com `TENANT_ENABLED=false`. O sandbox liga a rede de cada job ao próprio
contêiner do worker (`VVBUILDER_SANDBOX_ATTACH=<projeto>-worker-1`, com o projeto do Compose: `vvbuilder-local` ou o de cada instalação do plugin, o portão pelo nome `worker`), já que não há o
`tenant-net`. Os nomes seguem o `name: vvbuilder-local` do arquivo: o modo local não divide volumes nem imagens
(`vvbuilder-worker:local`) com uma instalação completa na mesma máquina, mas usa as mesmas portas, então só um dos dois
fica de pé por vez.

O GitHub continua sendo de onde vêm as issues e para onde vão os PRs. Em `localhost` o GitHub App nasce sem webhook e o
VVBuilder consulta as issues; para testar sem conta, o perfil `dev` sobe o GitHub simulado
(`docker compose -f docker-compose.local.yml --profile dev up -d`, com `GITHUB_URL=http://localhost:8095` e
`GITHUB_API_URL=http://fake-github:8095/api/v3` no `.env`; veja [Testar sem conta no GitHub](#testar-sem-conta-no-github)).

### Segredos dos cenários pelo VVPost

Sem o broker do Enterprise, o que o ambiente dos cenários marca como segredo (`__REQUIRED_SECRET__`) vem do cofre local
do VVPost aberto na mesma máquina, pelo Secret Engine dele (a API do HashiCorp Vault na porta 4460):

1. No workspace que o VVPost tem aberto, ligue os contêineres no `.vvpost/secrets-engine.json` (`"containers": true`,
   com `localMock.activeEnvironment` no ambiente dos cenários) e o botão **Secrets** da barra de status.
2. `vvpost secrets engine-token` mostra o token; ele vai no `.env` do VVBuilder como `VVPOST_SECRETS_ENGINE_TOKEN`.
3. `docker compose -f docker-compose.local.yml up -d` de novo, para o worker pegar o token.

Antes dos gates, o worker lê do engine, por `host.docker.internal`, só os nomes que o ambiente pede e que a rodada
não gerou (`segredos_vvpost.py`). A leitura acontece fora do sandbox: o token não entra nele, e os valores vão só para
o arquivo de segredos do `vvpost run`, que é apagado no fim. Os valores entram na máscara do log da aplicação, e o log
do passo diz só os nomes lidos e os que ficaram sem valor. Sem o token, ou com o engine desligado, os cenários rodam
só com o que a rodada gera, e o `vvpost doctor` aponta o que ficou faltando.
O que o doctor diz só do conector do próprio VVBuilder (o `vvbuilder`, que o plugin do VVPost põe no workspace e que
do sandbox não abre) fica fora do relatório dos gates.

Segredo que o ambiente pede e o cofre não tem vira uma pergunta no chat do job, em vez de cenário falhando: o worker
posta para a pessoa os nomes que faltam (nunca valores) e espera até 15 minutos. No VVPost, a conversa do job aparece como
esperando você; cadastre o segredo no cofre do workspace e responda "pronto" (o worker lê de novo) ou "seguir" (os
cenários rodam sem ele). Sem resposta no prazo, os cenários seguem sem o segredo. Não cole o valor no chat: o canal guarda
o texto.

Os ajustes finos (faixas do worker, autoajuste, condutor, Langfuse, VVCloud, máquinas extras) ficam só no
`docker-compose.yml`; o modo local passa as chaves dos agentes e os limites do sandbox. Quem precisa de mais passa para
a instalação completa.

### Repositório pelo VVPost, sem GitHub

O repositório pode ser o workspace aberto no VVPost, com o Git e as credenciais da sua máquina: sem conexão do GitHub,
sem GitHub App e sem token no VVBuilder. Quem leva o código é a página do plugin `vvpost-vvbuilder` no VVPost (precisa do
VVPost com `vvpost.repo` nas páginas de plugin):

1. Com o workspace do repositório aberto no VVPost, a página cadastra o repositório (`POST /api/repos/vvpost`, tipo
   `vvpost`) e manda o histórico commitado da branch principal num bundle do Git (`POST /api/repos/{nome}/vvpost`, em
   partes). Da segunda vez em diante vai só o que mudou desde o último commit que o orquestrador tem
   (`GET /api/repos/{nome}/vvpost` devolve o `head`). O que não foi commitado não vai.
2. Antes de cada passo de um job desse repositório, o worker aplica os bundles novos no repositório bare dele
   (`/data/repos/<nome>.git`), e o job clona dali como de um repositório local. Sem nenhum bundle, o passo para e diz
   para mandar o repositório pela página.
3. A cada gates, o worker manda a prévia: o que o job fez até ali (os commits e a pasta, como a entrega commitaria, sem a
   mídia das evidências) num commit sobre o HEAD, montado num index à parte, sem mexer na pasta nem na branch do job, e
   empacotado num bundle só com o que o workspace não tem (`PUT /api/worker/jobs/{id}/vvpost/previa`; a última fica, e
   o job a marca em `result.previa_vvpost`). Com o job aguardando aprovação, **Revisar no painel Git** no VVPost traz a
   prévia (`GET /api/jobs/{id}/vvpost/previa`, em partes) para uma ref escondida do workspace e abre o diff no painel Git,
   com aprovar, pedir mudança e recusar. A falha da prévia nunca derruba o passo. No diff, clicar no número de uma linha
   abre uma nota presa a ela; as notas vão com a decisão (`notas` em `POST /api/jobs/{id}/decision`: arquivo, linha,
   lado e o trecho lido) e bastam para pedir mudança sem o comentário. O Fixer recebe cada nota com o arquivo e a linha
   no pedido e, com o mecanismo `canal`, como uma mensagem aberta da pessoa para ele, pelo mesmo caminho dos achados do
   Revisor: ele responde resolvida ou contestada, e a revisão seguinte confere cada nota (`notas_diff.py`).
4. Na entrega, a branch `vvbuilder/job-<id>` fica no bare e volta ao orquestrador num bundle só com o que o job fez. A
   página traz a branch para o workspace (`GET /api/jobs/{id}/vvpost`), sem trocar a branch atual nem mexer nos
   arquivos. Quando a pasta não tem a principal do VVBuilder (o commit inicial ou um item juntado que ela nunca
   trouxe), o bundle só do job não aplica, e a página pede a branch com todo o histórico (`?completo=1`). O push e o
   PR ficam com você, pelo painel Git do VVPost.

O job desse repositório não abre PR nem comenta em issue: a entrega termina com a branch pronta para o VVPost trazer.

Um pedido que é só documentação (specs, diagramas, ADRs) vai com `modo: "documentacao"` em `POST /api/jobs` (no
plugin, o argumento `modo` do pedir e do iniciar-projeto). O prompt de cada passo de agente leva o escopo (só
documentos, nada de código, testes, contrato ou configuração), o passo spec não roda, e os gates não rodam a suíte:
conferem que o job mudou só documentos e que mudou algum. Um arquivo fora disso reprova, e o Fixer o desfaz
(`orchestrator/app/modo_doc.py`).

Um projeto (backlog) também roda nesse repositório: o orquestrador lê o backlog e junta cada item na principal dele, e
o workspace traz a principal numa branch própria do VVBuilder (a principal, com o prefixo das branches do VVBuilder) ([Projetos](projetos.md#projeto-no-workspace-do-vvpost-sem-github)).
O workspace sem nenhum commit é cadastrado com `"vazio": true`, e o VVBuilder começa o repositório. Um envio inteiro do
workspace (sem `since`) que não traz o último commit que o VVBuilder juntou é recusado com 409: traga a principal e
junte antes, senão os itens entregues sumiriam.

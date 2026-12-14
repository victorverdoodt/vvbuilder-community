## Projetos: do objetivo ao fim, item a item

Um **projeto** (`orchestrator/app/projetos.py`, aba Execuções, "Novo projeto", ou `POST /api/projetos`) leva um
objetivo grande pela esteira num repositório do GitHub ou no workspace do VVPost (kind `vvpost`, abaixo), vazio ou
não, com o mesmo agente e modelo em todos os jobs e todos no modo de investigação:

```json
{"repo": "dono/dw3-online", "objetivo": "Multiplayer online para ...", "agent": "opencode",
 "model": "deepseek/deepseek-v4-pro", "teto_usd": 20, "max_itens": 30}
```

1. **Planejamento**: um job que não implementa o objetivo. Escreve no VVPost a visão, a arquitetura (C4) e uma decisão
   por escolha que muda o rumo, define os gates no `vvbuilder.json` com um esqueleto que já passa neles e o backlog em
   `projeto/backlog.json` (`{"itens": [{"id", "titulo", "descricao", "criterio", "depende_de", "recursos_necessarios", "produz"}]}`, na ordem; os dois últimos em **Recursos da entrega**). É o único job que pode
   criar os arquivos dos gates que ainda não existem (os que já existem continuam revertidos) e sempre espera a
   aprovação no painel; aprovado, o PR entra na branch principal.
2. **Execução**: cada item vira um job comum. Gates e Revisor seguem valendo; passou nos gates e o Revisor
   não deixou achado bloqueante (nem o agente mexeu nos gates), o job é aprovado sem o score mínimo das regras, o PR
   entra e o próximo item começa. Com o Revisor pedindo mudança (veredito "mudar") e achado **importante**, o padrão
   (`aprovacao_automatica` do projeto: `sem_importantes`, ou `VVBUILDER_PROJETO_APROVACAO`) é uma rodada do Fixer com
   esses achados antes do merge; se a revisão seguinte ainda pedir mudança com importante, uma pessoa aprova no painel.
   `sem_bloqueantes` junta só sem bloqueante (o de antes); `nunca` faz a rodada e sempre espera uma pessoa. Muda no
   `POST /api/projetos` ou no `PATCH /api/projetos/{id}` (`""` volta ao padrão). Depois de cada item, o backlog é relido:
   o item que mostrou que o plano estava errado ajusta os que ainda não começaram (os feitos ficam).

**Itens em paralelo**: um item começa quando tudo do `depende_de` dele entrou (`[]` não depende de nada; sem o campo,
depende do anterior, então um backlog sem ele anda um por vez, na ordem). `paralelo` (1 por padrão, até 4, ou até `VVBUILDER_PROJETO_PARALELO_MAX`; no
`POST /api/projetos` e no `PATCH /api/projetos/{id}`) diz quantos itens prontos rodam juntos. Com itens rodando, o
próximo só começa se o gasto mais a média dos feitos por item rodando cabe no teto. O PR que não entra por conflito com
outro item que entrou antes não é refeito: um job "Resolver o conflito" parte da branch do mesmo PR com
`git merge --no-commit origin/<principal>` em andamento, o agente resolve só os marcadores (sem marcador, o Coder nem
roda), os gates rodam de novo (com o Gate 0, que recusa marcador) e o Revisor faz uma passada só nos arquivos que os dois
lados mudaram; aprovado, o mesmo PR entra. Só depois de 2 resoluções que não deram certo o item é refeito do zero sobre a
principal. Conflito e resolução que falhou não contam como falha do item (até 3 conflitos). A resolução que parou pela
máquina (o worker fora, o erro no código do próprio worker) não conta como resolução: a seguinte continua no mesmo PR.
Conflito nos arquivos do gerente (`projeto/backlog.json`, `AGENTS.md`, `NOTAS-GERENTE.md`, `docs/adr/*`, também
dentro de uma subpasta) fica com a versão da principal, sem agente: se só eles conflitaram, o Coder e o Revisor não rodam
e o job é só os gates. `VVBUILDER_ARQUIVOS_DO_GERENTE` troca a lista (padrões fnmatch separados por vírgula; `-`
desliga). Os arquivos de catálogo ou de acréscimo em que os dois lados só somam linhas (`*.jsonl`, `CHANGELOG.md` e os
padrões de `"conflitos": {"uniao": [...]}` no `vvbuilder.json` da principal, como `evidencias/INDICE.md`) ficam com as
linhas dos dois lados (`git merge-file --union`), também sem agente e sem o Revisor reler.
Quando a principal só mudou nesses arquivos (o gerente gravou o backlog depois dos gates, a corrida dos jobs 332 e 337
do DW3), nem há job de conflito: o deliver junta a principal na branch do PR no worker, envia e tenta o merge de novo, no
mesmo job, até `graph.ATUALIZAR_NO_DELIVER` vezes (3; `0` desliga). Quando a principal também mudou código (outro
item entrou antes), o deliver junta do mesmo jeito se o conflito que sobrar for só nesses arquivos: o merge fica na pasta
do item, os gates rodam sobre ele (`gates-atualizar-N`) e, passando, o worker envia e o merge tenta de novo. Conflito em
código, gates que falham ou o job que mudou de máquina no meio viram o job de conflito de sempre. Liga por padrão
(`VVBUILDER_JUNTAR_COM_GATES`, `0` desliga); `juntar_com_gates` no `POST`/`PATCH /api/projetos` vale acima (`"padrao"`
volta ao padrão). O conflito também não espera a fila: o item aprovado que conflitou abre o job de resolução no próximo
tick, fora das vagas do `paralelo`, e o item que espera a vez no merge olha o PR a cada `graph.ENSAIO_S` (60 s; até
5 ensaios): quando outro item entrou e o PR não junta mais, ensaia o merge com a principal nova (`deliver-ensaio-N`, com os
gates `gates-ensaio-N` quando a principal mudou código) e, juntando, a branch já fica pronta para a vez; com conflito em
código, o item sai da fila na hora e a resolução roda enquanto o dono da vez não entra. Os gates e o Revisor da resolução
continuam valendo. Liga por padrão (`VVBUILDER_ADIANTAR_CONFLITOS`, `0` desliga); `adiantar_conflitos` no `POST`/`PATCH
/api/projetos` vale acima (`"padrao"` volta ao padrão). E a resolução cujo Coder foi pulado não passa pelo
Revisor (o item e a principal já foram aprovados; os gates conferem a junção), até o Fixer mexer.
GitHub fora no merge (5xx ou sem resposta) é da máquina, não do item: o merge tenta de novo depois de
`github.ESPERAS_MERGE` (`10,30,90` s; `nenhuma` desliga), relendo o PR antes (o 502 que juntou mesmo assim não junta
de novo; o PR fechado não se junta). Esgotadas as esperas, o PR fica aberto com `merge_pendente` e o tick do projeto refaz
só o merge, sem job novo, depois de `projetos.MERGE_PENDENTE_ESPERA_S` (60 s, dobrando), até
`projetos.MERGE_PENDENTE_MAX` vezes (5); depois disso o item volta para a fila como falha da máquina, sem gastar tentativa.
Fila de merge: o item que já conflitou `VVBUILDER_PROJETO_VEZ_CONFLITOS` vezes (2; `0` desliga) ganha a vez. A resolução
dele começa antes dos outros prontos, mesmo com as vagas do paralelo ocupadas, e o deliver dos vizinhos espera ele entrar
para juntar (no máximo `projetos.VEZ_MAX_S`, 7200 s). Só espera quem divide arquivo com o PR em que o dono
resolve o conflito: o deliver compara os arquivos dos dois PRs, sem contar os do gerente e os de acréscimo (os que juntam
sem agente, mais os `conflitos.uniao` do `vvbuilder.json` da principal), e quem não colide entra direto
(`VVBUILDER_VEZ_POR_ARQUIVO`, `0` volta a segurar todos; sem o PR do dono, ou sem resposta do GitHub, espera). O painel e o `vez` do `GET /api/projetos/{id}` mostram o
dono da vez e quem espera desde quando (o M3 do DW3 foi aprovado 3 vezes e conflitou 3 vezes, um vizinho entrando antes).
`VVBUILDER_PROJETO_RESOLVER_CONFLITO=0` volta a refazer sempre. Quantas resoluções, quantas entraram, quantas entraram sem
o Coder nem o Fixer (`sem_agente`) e o custo delas saem em `conflitos` no `GET /api/projetos/{id}` e no painel. Dependência em ciclo ou id que não existe invalida o backlog.
`{"qualquer_de": ["5", "6"]}` dentro do `depende_de` basta um deles ter entrado (dois caminhos para a mesma hipótese:
o item segue com o primeiro que der certo). Item sem `depende_de` depende do anterior; quando uma releitura muda essa
dependência implícita (um item inserido no meio), o log do projeto avisa qual item passou a depender de quê. O Planner é
orientado a escrever sempre o campo, mesmo `[]`.

**Trem de merge** (desligado; `trem: true` no `POST`/`PATCH /api/projetos`): em vez de cada item entrar sozinho e rodar
a suíte inteira, os PRs aprovados entram em lote. Os grupos com `"lote": true` em `test.grupos` do `vvbuilder.json` não
rodam nos gates do item (o resultado diz quais ficaram para o lote, e a suíte do item vai grupo a grupo, com o cache);
aprovado, o PR abre e não entra: o item fica `no_trem` e a vaga do `paralelo` fica livre. O lote sai com `trem_lote` PRs
(4), quando o mais antigo espera `trem_espera_s` (600 s) ou quando nenhum item roda nem pode começar. Um job "trem" (só
gates, sem agente) pede ao worker a principal com os PRs na ordem (`git merge --no-ff` de `refs/pull/<n>/head`) e os
gates inteiros, com todos os grupos, uma vez (`trem-1`). O PR que não junta sai do lote e vira o conflito de sempre.
Passou: os PRs entram na ordem testada e os itens ficam feitos. Falhou: a busca binária nos prefixos do lote, sobre a
mesma base (`trem-2`, `trem-3`...), acha o primeiro PR que quebra; os de antes entram, ele volta ao item com um job que
conserta no lugar (a branch do PR com a principal, os gates com os grupos de lote, o Fixer com a falha) e os de depois
esperam o próximo lote. Se a principal mudou durante o trem, o lote é testado de novo sobre ela (até 2 vezes) antes de
entrar. Trem que falha pela máquina deixa os PRs na fila, e o próximo espera `trem_espera_s`, dobrando a cada falha
seguida (até 2 h). Voltar do trem conta como conflito (até 3). Desligar não tira da fila os PRs que já esperam. A fila e
o lote que roda saem em `trem_de_merge` no `GET /api/projetos/{id}`.

O **teto do projeto** (`teto_usd`) soma o gasto de agentes de todos os jobs dele: antes de cada passo, o job no teto
para como `budget_exceeded`, e nenhum item novo começa. O projeto **para** no teto, com o plano recusado ou quando um
item falha duas vezes (`TENTATIVAS`; a segunda tentativa recebe o motivo da primeira). A falha conta desde a última
entrega do item: a de antes de um PR que conflitou ou voltou do trem já foi superada; `POST /api/projetos/{id}/retomar`
(`{"teto_usd": 40}`, opcional) segue de onde parou, e `.../cancelar` para o job em andamento. Item esperando aprovação,
parado pelo botão ou no teto do job espera uma pessoa, sem contar como falha. O teto do próprio job (o gasto por job,
os turnos de um passo) para só o item (**parado**, no painel): os outros itens seguem, os que dependem dele esperam, e
o Retomar do job (ou do projeto) o devolve; o teto do projeto e o do mês do cliente param o projeto. Job cancelado por uma pessoa e
`nothing_to_do` (o Planner viu que o item depende de outro que não entrou) também não gastam tentativa: o item volta para a
fila e, no `nothing_to_do`, espera outro item entrar. O backlog da branch principal é relido quando um item entra, quando
um volta para a fila, antes de despachar o próximo e, com vaga e nenhum item pronto, a cada
`projetos.RELER_S` (120 s): um `depende_de` novo vale na hora, inclusive para item pendente, e um item novo sem
dependência sai sem esperar outro terminar. Com o projeto parado ou com um item que falhou, a fila não anda, mas segue a
principal no mesmo ritmo: o item pendente que sai do arquivo sai da fila, o novo entra, e o que falhou fica como está.
Na retomada, o item que ficou "rodando" com o job já terminado conta o fim antes de o projeto andar. Com o projeto parado, o item
rodando cujo job entra (o Retomar do job de um item que falhou, aprovado por uma pessoa) fica feito; se o motivo da
parada era só dele, nenhum item segue "falhou" e o gasto cabe no teto, o projeto volta a executar sozinho.

### Recursos da entrega: o que o item precisa ter à mão

Uma entrega que não é código (um vídeo do produto, um relatório, um site) precisa de coisas que o repositório do projeto
não tem: o produto para gravar, uma voz, uma página, um arquivo de terceiro. Nas sessões à mão, quem olhava o que tinha,
pedia o que faltava e mandava prototipar era a pessoa; no projeto é o orquestrador (`orchestrator/app/faltantes.py`), e o
repositório só declara. Nada disso sabe o que é vídeo: os campos servem a qualquer entrega.

- **`recursos_necessarios`** no item do backlog: o que o item precisa ter antes de começar, como texto ou
  `{"tipo", "para"}`: `produto` (o que a entrega mostra: um `repositorio`, uma `pagina` ou o `prototipo` cobrem),
  `repositorio`, `pagina`, `arquivo` (em `/entrada`), `credencial_demo`, `voz`, `midia_terceiro`, `ambiente`.
- **`produz`** no item: os caminhos de apoio que o item deixa no git além do que a issue pede (`["prototipo/*",
  "roteiro.md"]`). O worker confere que existem no PR (bloqueante `produz` da revisão mecânica) e o prompt diz que são
  entregáveis, não rascunho: o protótipo, a pesquisa, o roteiro e a documentação não se perdem.
- **A decisão, antes de abrir o item** (`faltantes.decidir`): com tudo coberto pelos `recursos` do projeto, o item segue.
  Falta um produto para gravar: a regra `sem_produto` da receita (`esteira.yaml`, etapa `desenvolver`; painel
  `sem_produto`) escolhe entre **pedir** (padrão), **prototipar** (o item abre com a ordem de produzir `prototipo/` primeiro,
  e o projeto ganha o recurso `prototipo`, que cobre os itens seguintes) e **parar**. Falta outra coisa: a esteira pede.
- **O pedido** é um **Espera você** tipado do protocolo (`pedido: {"tipo", "para", "detalhe"}`), guardado em `pedidos` do
  projeto; o item fica `aguardando_recurso`, fora da fila, sem contar como falha, e o projeto não conclui nem para por ele.
- **O gerente responde** por `POST /api/projetos/{id}/recursos`: `{"tipo": "repositorio", "ref": "dono/app"}` registra o
  recurso (o item que ficou coberto volta para a fila na hora), ou `{"item": "v1", "decisao": "prototipar" | "seguir" |
  "parar"}` responde sem registrar. O repositório ligado é clonado só leitura em `/entrada/repos/<dono__nome>` antes de cada
  passo; a `pagina` liga o mecanismo `web` nos jobs do projeto e a `voz` liga o `audio` (`faltantes.MECANISMOS`). O prompt do
  item lista os recursos liberados e o que o gerente decidiu seguir sem.

### O Revisor no projeto: régua, critério, visual e o que vem antes dele

- **Antes do Revisor**, o worker confere o diff sem agente. O passo vai ao Fixer sem gastar o Revisor quando o diff muda
  um caminho fora do `"escopo"` do item no backlog (`["src/m2/*", "tests/test_m2*"]`, globs) ou um dos `"artefatos"`
  do `vvbuilder.json`, o que só os gates e a evidência gravam (`["evidencias/*.json"]`). Os dois campos são opcionais.
- **Contexto curto**: no job de projeto, o Revisor recebe o critério do item, o diff, os quadros da evidência e os
  bloqueantes da revisão anterior, sem a issue inteira e sem o plano.
- **Régua fixa**: da 2ª revisão em diante, o Revisor confere só se os bloqueantes anteriores foram resolvidos
  (`"reaberto": true` no que continua) e se algo quebrou. Um bloqueante novo vira importante, a menos que seja de
  segurança, de perda de dados ou do critério.
- **Critério provado**: o veredito traz `criterio_provado`. Da revisão `regua.RODADA_APROVA` em diante
  (padrão 2), quando o critério está provado e só restam bloqueantes de teste ou de documentação, eles viram
  importantes. O item segue, e o hold do item continua valendo. Esses achados entram no prompt do próximo item, em
  "Pendências do Revisor".
- **Conferência visual**: quando a evidência tem imagem ou vídeo (no diff ou em `evidencias/midia/`), o worker extrai
  até `revisao.MAX_QUADROS` quadros (padrão 8) em PNG. O Revisor precisa passá-los pelo MCP visao e preencher
  `visual` (`imagem_mostra`, `criterio_pede`, `bate`). Se `bate` for false, é bloqueante. Quando o critério fala de tela
  e a evidência não tem imagem, o prompt avisa. Quando um JSON de evidência do diff (`evidencias/*.json`) cita arquivos de
  `evidencias/midia/` (em qualquer campo, como `"midia": {"arquivo": "evidencias/midia/m8-troca.gif"}`), só esses arquivos
  e a mídia do diff entram: a suíte inteira dos gates regrava a mídia de todos os itens depois do clone. Sem nenhuma
  citação, entra a mídia de `evidencias/midia/` que não está versionada e é mais nova que a pasta do job. Os quadros vão
  ao Revisor com o caminho inteiro.
- **A mídia citada vem do canal** ([decisão 2](decisoes/0002-canal-do-job.md)): depois de `code`, `fix` e `evidence`,
  a mídia que um JSON de `evidencias/` cita sobe para o canal do job, guardada pelo sha256 no servidor (o bucket do VVCloud
  ou o volume do orquestrador), e o JSON
  ganha `"sha256"` ao lado do caminho. Antes de cada passo, a mídia citada com `sha256` que falta na pasta do job (outra
  máquina, pasta limpa, item já entregue) é baixada para o mesmo caminho, e o teste que confere o arquivo passa sem a
  captura entrar no git. O que o canal não tem vira aviso no resultado do passo, com o motivo.
- **Conferência visual que falha fechada** (esteira nova, `visual_fechada`): o worker conta as chamadas do Revisor ao
  MCP visao no passo e diz se havia o que ver (`visual_exigido`, `visual_quadros`, `visual_vistos` na revisão do job).
  A conferência é inconclusiva quando o passo dela falhou, quando havia o que ver e `visual` veio vazio, quando `bate`
  é null (o Revisor não conseguiu ver) ou quando `bate` é true com quadros e nenhuma chamada ao MCP visao. Inconclusiva
  nunca aprova sozinha: o item espera uma pessoa no painel. A imagem que não bate continua sendo bloqueante.
- **Modelo**: `"modelo_revisor"` no item do backlog, ou no projeto por `PATCH /api/projetos/{id}`, troca o modelo do
  Revisor e mantém o agente do projeto. Para um item que já está rodando, use
  `PATCH /api/projetos/{id}` com `{"modelo_revisor_itens": {"26": "deepseek/deepseek-v4-pro"}}`, que vale a partir da
  próxima revisão. O resultado do job guarda `revisoes`, com a rodada, o agente, o modelo e o veredito de cada revisão.
- **Modelo do item**: `"modelo"` no item do backlog (mesmo formato do `model` do projeto) vale no Planner, no Coder e
  no Fixer só desse item; o Revisor segue o `modelo_revisor` e o resto do projeto, o `model` do projeto. É lido a cada
  passo; o item pendente pega a mudança do backlog na releitura dos itens. `"modelo_forte"` diz para onde o Fixer sobe
  depois de rodadas sem avanço (esteira nova `escalar_modelo`).
- **Ciclo curto do Fixer**: o prompt do Fixer traz os grupos de `test.grupos` cujo `depende` casa com um arquivo citado
  nas falhas (sem nenhum, com um arquivo do diff do item), com o comando de cada um. Ele repete só esses enquanto corrige
  e roda a suíte inteira uma vez no fim; os gates rodam tudo depois. Sem grupos, o prompt cita os arquivos de teste das
  falhas.
- **Revisor em paralelo com os gates**: `PATCH /api/projetos/{id}` com `{"revisor_paralelo": true}` faz o Revisor
  começar junto com os gates, no mesmo diff. O worker roda os dois no mesmo sandbox, e o Revisor lê uma cópia da pasta
  do job (um git worktree em `job-<id>/revisao`) com o que o agente deixou antes dos gates. Com o smoke do item
  (esteira nova `smoke_antes`), o Revisor só começa depois que o smoke passa: smoke reprovado não gasta revisão. O que o smoke
  gravou nesta rodada (os JSONs de evidência e os arquivos novos ao lado deles, como os quadros) é copiado por cima da
  evidência antiga na cópia, e o resultado do smoke vai no prompt valendo mais que a evidência que o Fixer deixou (DW3,
  06/11: no gates-25 do 423 o Revisor leu uma evidência antiga e custou um fix a mais). Se um gate falha, o
  worker para o Revisor na hora, sem esperar o resto dos gates (o primeiro grupo de testes reprovado basta; DW3, 7 dias até
  08/11: US$ 21 dos US$ 45 dos gates foram de Revisores em rodadas reprovadas). A revisão é descartada e os bloqueantes
  que ele já tinha vão ao Fixer como informação. Se os
  gates passam, a revisão fica pronta, e depois da evidência só roda a conferência visual (`critique-visual`). Sem
  imagem na evidência e sem critério de tela, ela responde sem agente. A linha de `revisoes` marca `paralelo`, para
  comparar com a revisão de depois da evidência. Fica fora na resolução de conflito e no pedido de mudança da revisão
  humana. O Revisor em paralelo não tem o MCP oraculo. Um worker sem suporte ignora o pedido, e a revisão vem depois
  da evidência.
- **Teto e modelo com o projeto rodando**: `PATCH /api/projetos/{id}` com `{"teto_usd": 60}` muda o teto a partir do
  próximo passo. Se o projeto parou pelo teto, ele é retomado. `{"model": "opencode-go/deepseek-v4.1-flash"}` troca o
  modelo do projeto e o dos jobs dele que estão rodando, a partir do próximo passo (`""` volta ao padrão da CLI). Campo
  que o `PATCH` não conhece responde 422.
- **Teto de itens**: `PATCH /api/projetos/{id}` com `{"max_itens": 40}` muda o máximo de itens do backlog; o próximo
  tick relê com o máximo novo. Backlog com mais itens que o máximo entra até o máximo, e o resto fica fora da fila com
  aviso: `aviso_backlog` no projeto (`GET /api/projetos`, linha do projeto no painel), no diagnóstico do projeto e em
  "Espera você" (`/api/espera`), com quantos e quais ficaram de fora. Backlog que não relê (JSON inválido, ciclo) também
  fica no aviso; o aviso some na releitura em que tudo cabe. Vale também com o projeto parado ou com item que falhou,
  que segue a fila da principal de `RELER_S` em `RELER_S`.

### A esteira nova: as mudanças do estudo das intervenções, por projeto

O estudo das intervenções do dono no DW3 (seção 4.5 do artigo) propõe mudanças na esteira. Cada uma tem um nome e liga
por projeto, com `PATCH /api/projetos/{id}` e `{"esteira_nova": ["visual_fechada"]}` (`[]` volta à esteira de hoje;
nome desconhecido responde 422). `VVBUILDER_ESTEIRA_NOVA` (nomes separados por vírgula, ou `todas`) liga em todo
projeto e nos jobs fora de projeto. O padrão é nenhuma: a esteira nova vai para um projeto de validação, rodado com os
mesmos itens nas duas esteiras.

| Nome | O que muda |
|---|---|
| `visual_fechada` | A conferência visual inconclusiva não aprova sozinha (ver "Conferência visual que falha fechada" acima). |
| `gate_uma_passada` | O item que fecha um marco roda os gates numa passada, com o cache dos grupos que não mudaram, como os outros itens. Sem ela, a 1ª passada do marco roda a suíte inteira sem cache e cada correção roda duas (os grupos mudados e a suíte inteira). |
| `smoke_antes` | Os gates rodam antes o `smoke` do `vvbuilder.json`, depois da preparação e antes dos testes. Se ele sai com erro, ou se um JSON de `smoke.evidencia` gravado por ele traz em `smoke.campo` (padrão `resultado`) um valor de `smoke.falha_se` (padrão `nao_alcancado`), o passo vai ao Fixer sem a suíte nem o contrato. Sem `smoke` no repositório, nada muda. |
| `fix_exige_diff` | A rodada do Fixer precisa mexer no que bloqueou. Sem nenhum arquivo, só com documentação (`.md`, `docs/`, `NOTAS*`), ou fora dos arquivos e das pastas que os bloqueantes do Revisor citam, o job volta ao Planner com o bloqueio e o plano anterior, e o Fixer roda de novo numa sessão nova, com o plano novo. Isso acontece até `graph.REPLANOS_MAX` vezes por job (padrão 1) e pode passar uma rodada do teto de correções. O pedido de mudança de uma pessoa não passa por essa conferência. |
| `reserva_estimativa` | O despacho do próximo item reserva, para cada item rodando, a estimativa dele menos o que ele já gastou. A estimativa é a mediana do custo por turno dos itens feitos da mesma classe (marco ou comum) vezes os `turnos` do item, ou, sem turnos, a mediana do custo por item dessa classe. A reserva de hoje (a média dos feitos vezes os rodando) conta de novo o que eles já gastaram: no DW3, em 04/11 17:13Z, com US$ 162,96 de 171,28, ela segurou o 62 até o teto subir. O log do projeto também avisa a 50% e a 90% do teto, com a estimativa do que falta. |
| `vigia` | O vigia de eventos do projeto (`status.py`) roda no líder a cada `status.VIGIA_S` (padrão 60 s) e grava avisos: item feito (com o cartão quando fecha um marco), job que falhou, job esperando uma pessoa, passo acima do p90 do mesmo passo no projeto (com 5 amostras ou mais), projeto parado e o cartão a cada `status.RESUMO_H` horas (padrão 2). Cada aviso sai uma vez (chave única no banco), em `GET /api/projetos/{id}/avisos?desde=<id>` e, com `VVBUILDER_AVISOS_URL`, por POST em JSON (`content` e `text`, o formato do webhook do Discord e do Slack). A primeira volta num projeto grava o que já aconteceu sem mandar, só o resumo. O vigia só lê e avisa. |
| `mapa_fluxo` | Em todo item de projeto, antes do plano, o passo `fluxo` (o Planner numa sessão própria, com o MCP do oráculo quando o repositório tem) mapeia de uma vez o fluxo inteiro que o critério exercita. Para cada etapa, registra o estado de entrada, o disparo, os endereços e valores, o que cada lado entrega e como medir. Depois valida o caminho de ponta a ponta na própria pasta, que serve de cópia e volta ao estado de antes no fim do passo, ajustando um spike até o critério passar ou até achar o que impede. O mapa (`prompts/fluxo.md`) começa com `Validado: sim`, `em parte` ou `não`, traz a tabela das etapas com o valor medido, o que o spike precisou mudar e o que ficou NÃO MEDIDO. Ele vai no prompt do Planner e no fim do plano, em `## Mapa do fluxo validado`, e com o plano chega ao Coder e ao Fixer. A pergunta do Planner reaproveita o mapa já feito (`result.fluxo`), e o passo que falha deixa o plano seguir sem ele. No DW3, o item 28 levou cerca de 22 h e 21 rodadas indo de etapa em etapa (velocidade, piso de HP, cursor, código de KO, janela de troca), quase tudo por falta de medição antes do fix. |
| `verificar_bloqueantes` | Todo bloqueante do Revisor passa por um modelo barato antes de ir ao Fixer; o que ele não confirma vira importante (ver [Revisor](revisor.md)). |
| `teto_revisor` | A 3ª revisão com bloqueante no job deixa o job aguardando a nota do gerente em vez de outro fix (ver [Revisor](revisor.md)). |
| `descobrir` | No item marcado (`"descobrir": true` no backlog, ou `"marco": true`), o passo `discover` roda depois do plano e antes do código, no mesmo worker do Planner (com o MCP do oráculo quando o repositório tem): confere cada suposição do plano no oráculo, no guia, no decompilado ou num spike que não fica (a pasta volta ao estado de antes), e as descobertas, com a fonte de cada uma, entram no fim do plano em `## Descobertas`. Se o passo falhar, o Coder segue com o plano. Baixar material de fora continua com o dono. No DW3, 23 mensagens do dono eram orientação técnica ("consulte o oráculo", "o overlay está no Ghidra"). |
| `especificar` | Spec driven: depois do plano e antes do Coder, o passo `spec` grava a especificação no workspace VVPost pelas ferramentas do MCP `vvpost` (a página `type: proposal`, os requisitos `type: requirement`, o contrato num `edit_project` e os cenários com `requirements`, ainda falhando; repositório sem workspace começa por `create_project` e `backend_contract`). O resumo entra no fim do plano em `## Especificação gravada no VVPost` e o Coder implementa até os cenários passarem. Mudança só de tela, texto ou refatoração responde `Nada a especificar` e segue com o plano. Vale também fora de projeto, e o compose do modo local (o do plugin do VVPost) já sobe com ela ligada (`VVBUILDER_ESTEIRA_NOVA=especificar`). |
| `documentar` | O item que entra ganha a ficha (`ficha.py`), sem agente: tempo, custo (com as tentativas antes), rodadas de correção, modelos, o PR, a frase de achado (o resumo do Revisor) e a mídia das evidências conferida: a assinatura bate, o PNG e o GIF têm largura e altura de quadro (16 px ou mais), e o GIF diz quantos quadros tem. Item de marco sem mídia que abra, ou com imagem quebrada, vai para o log do projeto como "conferir". A ficha fica em `GET /api/projetos/{id}/fichas` e vai junto no aviso de item feito do `vigia`, em Markdown pronto para o paper. O texto de conclusão e a consolidação do paper ficam com o dono. No DW3, 29 mensagens do dono eram "alguma imagem nova no paper?" e imagem quebrada. |
| `auto_cura` | O item parado por tempo ou pela máquina (`projetos.TEMPO_MAX` vezes seguidas, fora a cota, que já volta sozinha) volta para a fila sozinho, como no Retomar (com o checkpoint da última tentativa), até `projetos.AUTO_CURA_MAX` vezes por item (padrão 2), `projetos.AUTO_CURA_ESPERA_S` depois de parar (padrão 600) e só com um worker saudável no ar: heartbeat no último minuto e meio, folga de disco e sem drenar. Enquanto o item ainda pode voltar, o projeto espera em vez de parar. Esgotadas as voltas, ele para para uma pessoa, como hoje. No DW3, 37 mensagens do dono eram "retoma" depois de o Docker, o disco ou a sessão voltarem. |
| `regulador` | O ajuste de CPUs do worker (`worker/vvbuilder_worker/ajuste.py`) aplica a recomendação nos jobs do projeto: o orquestrador manda `"ajuste": "aplicar"` no passo, e o sandbox do job recebe os CPUs aprendidos (`docker update --cpus`), dentro da faixa do dono (`ajuste.LIMITES`, ex. `code,fix=1-6;gates=2-10`) e do teto global (`ajuste.TETO`). Os outros jobs do worker seguem em `observar`, e `VVBUILDER_AJUSTE=0` no worker desliga para todos. Memória só se recomenda. No DW3, 38 mensagens do dono pediam CPU, vagas ou paralelo (o code a 198% de 2 CPUs com o host ocioso). |
| `delegacao` | A política de delegação do projeto (`delegacao.py`) vale: `PUT /api/projetos/{id}/delegacao` com `{"regras": [{"acao": "retomar", "ate": "2026-11-06T00:00:00Z", "itens": ["62"]}]}` (sem `ate`, até alguém tirar; sem `itens`, o projeto inteiro). As ações: `retomar` (o item parado por tempo volta sozinho, como na `auto_cura`), `aprovar_com_revisor` (o job segurado pelo gerente, não pelo `revisao_humana` do item, entra quando o Revisor aprovou sem bloqueante e a visão não ficou inconclusiva; a regra `nunca` do projeto segue valendo), `corrigir_infra` e `atualizar_em_folga` (o gerente registra o uso em `POST /api/projetos/{id}/delegacao/{acao}`, que responde 403 fora da política). O teto e o saldo, o critério, mudar teste por motivo que não seja infraestrutura e o Docker do PC não se delegam: o PUT recusa. Cada uso vai para o log do projeto. No DW3, 41 mensagens eram "pode aplicar" ou "vou dormir", com a autorização ampla renovada 5 vezes. |
| `criterio_auditado` | Depois de o Revisor aprovar o item com critério, o Auditor da prova (`grafo_auditoria.py`, nó `auditoria` no grafo) lê o critério, o diff e a mídia numa sessão nova, com o agente do Revisor (outro que o Coder), e responde a um checklist fixo e genérico (`prompts/auditoria.md`): cada frase do critério tem campo da evidência e trecho de código; a ação sai da entrada real, não de escrita no estado nem de hook; cada campo é medido no sistema sob teste, não copiado, literal ou lido duas vezes da mesma fonte; não há atalho que só a prova liga; a mídia mostra a ação inteira. O item pode acrescentar perguntas (`"auditoria": ["..."]` no backlog, até 8). Cada "não" com o trecho vira bloqueante e volta ao Fixer; sem rodada sobrando, ou se o Auditor não rodar, não há aprovação automática. No DW3, o job 421 (item 62) passou nos gates e no Revisor com a jogada saindo de um hook e o "resultado igual" comparando o servidor com ele mesmo. |
| `escalar_modelo` | Cada rodada do Fixer grava a assinatura do que foi corrigir (os gates que falharam com o que não foi alcançado, ou os bloqueantes do Revisor e da auditoria, sem os números que mudam de uma rodada para outra). Com duas rodadas seguidas sem avanço medido, a mesma assinatura antes e depois de cada uma, a próxima rodada vai no modelo forte: o `"modelo_forte"` do item no backlog ou o irmão forte do modelo de agora (`deepseek-flash` vira `deepseek-v4-pro`, `claude-haiku-5-5` vira `claude-sonnet-5-5`), dentro do teto do job e do projeto. Quando a assinatura muda, a rodada seguinte volta ao modelo de antes. As subidas ficam em `result.escaladas` e no log do job (`grafo_escalar.py`). Job com o agente `auto` já sobe de nível pelo roteador. No DW3, o job 420 (item 28) ficou três rodadas no `deepseek-flash` no mesmo menu de troca. |
| `criterio_no_plano` | No item com critério, o Planner recebe as frases do critério numeradas e termina o plano com a tabela `## Testes do critério`: para cada frase, o teste que a prova (arquivo e nome), a fonte da medida (a entrada que o usuário também usa, a RAM ou a tela de cada instância que a frase cita, o servidor, um arquivo gerado) e o que ele confere. O Coder escreve esses testes primeiro e não troca a fonte. Frase sem linha, linha sem teste ou sem fonte, ou fonte que só a prova controla (hook, variável de ambiente, atalho, escrita direta no estado, literal) fazem o Planner reescrever só a tabela uma vez (`plan-criterio-1`); se ainda faltar, o job segue com o aviso no log. A tabela fica em `result.testes_criterio`, vale também no replanejamento e, com `criterio_auditado`, vira mais uma pergunta do Auditor: cada teste existe no diff e mede da fonte declarada (`grafo_criterio.py`). No DW3, o job 421 (item 62) forçava a jogada por um hook e comparava o servidor com ele mesmo. |
| `explorador` | No plano, no código e na correção, o MCP `oraculo` ganha a ferramenta `explorar(state, ler, sequencias)`: até 8 sequências curtas de botões (`{"botao": "DOWN", "modo": "segurar", "quadros": 20}`, `{"botao": "CIRCLE"}` para tocar, `{"espera": 10}`), todas a partir do mesmo save state do caderno do item e comparadas com a mesma rodada sem entrada. A resposta é a tabela sequência → bytes que mudaram nas regiões da RAM pedidas e quanto da tela mudou, com o PNG do último quadro de cada uma em `.vvbuilder/oraculo/`. Tudo roda numa abertura do PCSX-Redux (o pad 1 da porta 1 por `setOverride`/`clearOverride`, o state recarregado entre as sequências), sem o agente escrever código para isso; o portão só deixa chegar à rota o job cujo projeto liga a flag (o emulador do kit de PS1, que estende a ferramenta re). No DW3, o item 62 levou três correções para ver que o cursor anda com o botão segurado, e o 28 ficou três rodadas no menu de troca. |
| `memoria_itens` | Cada item que entra grava a prova dele no índice do projeto (`provas.py`): o critério, os arquivos do diff que provam (testes, ferramentas, evidências, cenários, smoke), o mapeamento da auditoria (frase → campo → arquivo), os testes do critério do plano e o resumo do Revisor, com o PR. O plano e o discover do item novo recebem a seção "Como o projeto já provou critérios parecidos", com até 3 provas escolhidas pelas palavras em comum com o título e o critério e, com o modelo local de embedding, pelo sentido. O índice se completa sozinho na primeira consulta com os itens já feitos. `GET /api/projetos/{id}/provas` lista o índice. No DW3, o item 35 já comparava as telas das duas instâncias, e o 62 não reaproveitou. |
| `dividir` | O item que patina se divide sozinho em pedaços entregáveis, com dependência (`grafo_dividir.py`, nó `dividir` no grafo; `projetos_divisao.py`). Antes de mandar o job para mais uma rodada do Fixer, ou de desistir dele, a esteira olha as rodadas do item, contando as tentativas anteriores: com 4 ou mais (pelo menos uma neste job), com as correções no fim e 3 ou mais, ou com o item custando 3 vezes a mediana dos itens feitos, ele patina. Não patina o job com uma nota do gerente que pede para não dividir ("não divida", "sem quebrar"; sem conseguir ler as notas, também não divide), nem o pedido curto do Revisor ou da auditoria (até 2 bloqueantes, cada um com o arquivo ou em poucas palavras, que não seja o mesmo bloqueio de volta): esse cabe numa rodada. O passo `dividir` (o Planner, numa sessão nova, sem mudar arquivos, com o caderno, as notas do gerente no pedido e as provas parecidas do projeto) recebe o critério da branch principal agora (não o da issue do job), as frases numeradas, o backlog atual, o que cada rodada tentou e o que bloqueia, e propõe de 2 a 4 pedaços em JSON (`prompts/dividir.md`): cada frase do critério em algum deles ou em `cobertas`, com o id do item que já a cobre (aí basta o primeiro pedaço), dependência só para trás, e o primeiro é o que este job entrega. O pedaço que repete o critério de um item do backlog não vale. O Planner pode recusar (`{"nao_dividir": "..."}`), e a nota que chega com ele dividindo refaz a proposta. Como no recorte à mão, o item fica com o primeiro pedaço (o id, o job, as tentativas e quem depende dele ficam) e os outros entram logo depois dele como itens novos (`62b`, `62c`), com `"dividido_de"`, que lhes dá o caderno e as notas do gerente do item, e herdam o modelo, o escopo, o smoke e a revisão humana. O líder dos projetos abre um PR com o backlog novo sobre a principal (a proposta que partiu de outro critério, ou com um id que já existe, não vale) e nunca o junta: dividir muda o critério de pronto, e quem decide é uma pessoa, que pode editar o PR antes. O job espera até 2 h (a divisão aparece em `/api/espera`); juntado o PR, o projeto troca o item na mesma hora pelo que está na principal; fechado, a divisão é recusada; a issue do job ganha o critério novo, o job ganha 2 rodadas de correção e volta ao modelo de antes, e, com os gates passando, o Revisor (e a auditoria) olham de novo contra o critério menor. Proposta inválida, GitHub que recusa, o líder que não abre o PR em 5 min ou a pessoa que não decide em 2 h: o job segue o caminho de sempre. O título, a descrição e o critério do item rodando seguem a principal a cada releitura, e o Fixer recebe o critério novo quando ele muda depois de o job começar. Um item se divide uma vez (o pedaço não se divide de novo). O pedido e o estado ficam em `result.divisao` do job. No DW3, o 421 (item 62) e o 423 (item 28) chegaram a 10 e 11 rodadas de correção numa madrugada até o gerente dividir à mão (vvbuilder-DW3#69), e o 421 passou nos gates no primeiro fix depois do recorte; com as rodadas das tentativas anteriores (6 e 3), os dois teriam se dividido no gates-1, às 23:56 e às 00:44. Nos primeiros casos reais (05/11) a divisão partiu do critério de antes do recorte, repetiu o item 64, ignorou as notas 151 e 153 ("NÃO divida o 62"), tratou como patinar os 2 pontos pequenos da auditoria final e juntou sozinha os PRs #71 e #73: é o que as regras acima fecham. |
| `fatos_projeto` | O registro dos fatos do projeto, com selo (`fatos.py`): cada fato diz se foi MEDIDO (com a fonte), se é NÃO MEDIDO ou se CAIU (com o motivo). O agente escreve na seção "## Fatos" do `NOTAS.md` do caderno, uma linha por fato (`- MEDIDO (onde mediu): o fato`, `- NÃO MEDIDO: o fato`, `- CAIU: o fato (por quê)`), e o caderno que o worker manda entra no registro; quem acompanha o projeto grava pelo `POST /api/projetos/{id}/fatos` (medido só com a fonte; sem `item`, vale para o projeto inteiro). Todo passo de agente do item (plan, code, fix, critique, analyze) recebe a seção "Fatos do projeto" antes da parte do job: os fatos do próprio item, até 12 do projeto mais parecidos com o item e até 6 hipóteses que caíram, com teto de ~1.500 tokens. O que caiu só volta a valer com um MEDIDO. `GET /api/projetos/{id}/fatos` lista o registro. No DW3, em 06/11, o 427 voltou ao fix pela batalha que trava o Item, que o mapa e uma nota já davam como caída, e o 425 consultou 0x8009EA74 no oráculo em 3 passos. |
| `plano_revisado` | Em sombra: depois do plano (e da tabela dos testes do critério), um passo `plan-revisao` numa sessão nova, sem a conversa do Planner, lê a issue, o plano e o código que ele cita e confere se o Coder pode implementar sem perguntar: nenhuma decisão de desenho em aberto, os arquivos e funções citados existem, nada que o repositório já tenha ou que a issue não peça (`grafo_plano_revisao.py`, `prompts/prontidao.md`). Só registra o veredito ("pronto" ou "refazer") e os achados em `result.plano_revisao` e nos eventos; o plano segue igual. `GET /api/esteira/plano-revisao` compara os dois vereditos em rodadas de correção, entrega e custo do passo: é a medida para ele passar a valer. Vem do elephant-goldfish do Google (o revisor sem a conversa de quem escreveu). |

**Como estamos**: `GET /api/projetos/{id}/status` devolve o cartão do projeto, para qualquer projeto e sem precisar ligar nada. Ele traz os feitos e o total, o que está rodando (o passo, os minutos nele e a mediana do passo no projeto), os prontos na fila, as falhas das últimas 2 h, o que espera uma pessoa, o gasto e o teto, o ETA pela vazão das últimas 6 h e os itens em risco (2 falhas ou mais). O campo `texto` traz o mesmo cartão em poucas linhas, e o botão "Como estamos" do projeto no painel mostra esse texto.

O `smoke` no `vvbuilder.json`, para `smoke_antes`:

```json
"smoke": {"command": ["python3", "tests/smoke_item.py"], "timeoutSeconds": 300,
          "evidencia": ["evidencias/*.json"], "campo": "resultado", "falha_se": ["nao_alcancado"]}
```

Só os JSONs gravados durante o smoke contam: o de outro item que ficou na pasta não decide este. Um item do backlog pode
trazer o seu `"smoke"` (os mesmos campos), que vale por cima do do repositório: o item troca o comando e o `env` e
herda o resto, como `{"smoke": {"command": ["python3", "-m", "unittest", "tests.test_m6_duelo.ProvaTest"], "env":
{"VVBUILDER_M6_DUELO_JOGO": "1"}}}` com `"campo": "status"` no do repositório.

O smoke que trava não espera o teto: com `"parado_s": 90` e `"progresso"` (a regex da linha da saída que conta como
progresso; sem ela, qualquer linha), o worker para o smoke que passa 90 s sem progresso e ele falha na hora. O relógio começa no primeiro progresso: a build e a subida antes dele contam só no `timeoutSeconds`. A saída do
gate leva o motivo, a última linha de progresso, o fim da saída e os JSONs de `smoke.evidencia` como estavam. No DW3, o
smoke do duelo do 423 tem uma linha com `/moves` por jogada (17 s no maior intervalo enquanto joga) e ficou 644 s
parado até o teto de 900 s: `{"parado_s": 90, "progresso": "\"rota\": \"[^\"]*/moves\""}`.

### Nota do gerente: orientar o job que está rodando

Quem acompanha um job escreve uma nota pelo botão **Nota ao agente** do job no painel ou por
`POST /api/jobs/{id}/nota` (`{"texto": "...", "by": "quem"}`); `GET /api/jobs/{id}/notas` lista as que valem. A nota
fica nos eventos do job com o autor e vai:

- no prompt do próximo passo de agente do job (plan, code, fix, analyze, critique);
- para o passo que já roda: a resposta do ping do log a leva ao worker, que grava `NOTAS-GERENTE.md` no caderno do
  item (`/caderno` no sandbox) ou em `.vvbuilder/` da pasta do job. O prompt diz ao agente para reler o arquivo antes de
  cada decisão grande, e a continuação por tempo ou por turnos leva as notas novas;
- para as tentativas seguintes do mesmo item de projeto: as notas de qualquer job do item valem para os próximos.

A nota orienta o agente; não muda os gates, a revisão nem a política.

**Segurar para revisão humana.** `POST /api/jobs/{id}/segurar` (`{"by": "victor"}`; `{"segurar": false}` desfaz), ou o
botão no painel, tira o merge automático do job, inclusive num item de projeto: aprovado pelos gates e pelo Revisor, ele
espera uma pessoa aprovar ou pedir mudança no painel. No backlog, `"revisao_humana": true` num item segura todos os jobs
dele (tentativas e resoluções de conflito).

**Aguardar a nota do gerente.** `POST /api/jobs/{id}/esperar-nota` (`{"by": "victor"}`) segura só aquele job enquanto
quem acompanha mede: o próximo passo de agente (plano, código, correção, revisão) não sai, e o job fica parado com
esse motivo. O passo de agente que já roda também para, e volta do começo na retomada; com `{"agora": false}`, ele
termina e só o próximo espera. Os
gates e os outros jobs seguem. A nota nova do job (`POST /api/jobs/{id}/nota`) solta a espera e retoma o job, e o passo
seguinte já leva a nota. `DELETE /api/jobs/{id}/esperar-nota` solta sem nota. O botão geral de parar não solta quem
espera a nota (`espera_nota.py`). A espera pedida por uma pessoa não vence; a que a esteira pede no teto de rodadas
(`teto.py`) traz a nota dela, que entra sozinha depois de 20 min sem resposta. No DW3 (05/11), o fix-22 do 423 rodou vazio esperando o mapa do gerente e custou
US$ 0,18 (9 turnos).

**Job parado: o orquestrador resolve antes de chamar o dono.** O orquestrador percebe sozinho o job que deixou de
andar, de projeto ou não (`alerta_parado.py`, no líder, a cada minuto): o que terminou em `failed`, `gates_failed` ou
`release_failed`, o que parou no teto de gasto (`budget_exceeded`), o que aguarda a nota do gerente, o que está no painel
de aprovação com bloqueante do Revisor ou da auditoria e o que está rodando sem evento novo há mais de
`alerta_sem_evento_min` minutos (padrão 30; 0 desliga só essa checagem). Antes de chamar o dono, ele tenta pelos
caminhos que já existem: o Retomar do job (falha do worker ou da esteira), os gates de novo sobre a principal (o
`gates_failed` fora de projeto, sem correção a mais), a nota da esteira passado o prazo dela, o pedido de mudança com os
bloqueantes (nunca aprova) e a condução do job de novo (sem passo na fila nem rodando e sem a condução viva: o "já está
rodando" não conta como tentativa). O passo que espera a cota do provedor (`result.esperando_cota`) não é "sem evento":
o dono é chamado na hora, sem tentativa, para recarregar o saldo, colar outra chave em Regras ou trocar o modelo, e o
episódio fecha quando o passo volta a rodar. O item de projeto que falhou
fica com o projeto, que já abre outra tentativa. São no máximo `alerta_tentativas_max` tentativas por job e tipo de
parada (padrão 2), com `alerta_espaco_min` minutos entre elas (padrão 10); cada uma vira um evento do job, e a que deu
erro não se repete. As tentativas nunca mudam teste, gate, critério nem teto, não juntam PR, não aprovam e não mexem em
produção, deploy nem worker.

Sem worker no ar, ou com um passo do job em estado desconhecido (sem sinal e sem prova de que o agente parou, ver
[Operação](operacao.md#recuperação-só-com-prova)), vem primeiro a escada da recuperação (`recuperacao_worker.py`):
esperar o sinal voltar (`alerta_worker_espera_min`, padrão 5), tirar a drenagem que um script automático deixou para trás
(a de uma pessoa e a fixa ficam) e pedir ao vigia local da máquina o reinício do contêiner com a mesma imagem
(`alerta_worker_reinicios_max` vezes, padrão 2; ver [Operação](operacao.md#vigia-local-do-worker)). A escada não
devolve passo para a fila: o reinício é a prova, e sem ele o dono é chamado para ligar a máquina ou confirmar a parada
(`POST /api/tasks/{id}/parou`). O job cujo disjuntor abriu (três falhas de início na mesma cadeia) escala na hora, sem
tentativa automática.

O dono só é chamado, pelo webhook de `VVBUILDER_AVISOS_URL` (e nos avisos do projeto, com o vigia ligado), quando as
tentativas acabaram e o job segue parado, quando a saída é dele (subir o teto, a cota do provedor que acabou, o deploy
ou a produção que falhou, a nota que uma pessoa pediu, o projeto parado, o passo que roda com sinal e sem evento, o
passo que nenhuma máquina pega) ou quando a escada do worker acabou sem ele voltar. O aviso diz o que foi tentado e o que falta. Os episódios ficam na
tabela `alertas_job`, no máximo um aberto por job, com o estado: `resolvendo`, `resolvido` (andou sem chamar o dono) ou
`escalado`, e só o escalado ganha o aviso "voltou a andar". `GET /api/alertas/jobs` lista os abertos (`?todos=true`,
os últimos 100). O job parado pelo botão geral de parar fica de fora, e o parado desde antes de o alerta existir só fica
gravado (`anterior`). No DW3 (27/11), dois jobs ficaram uns 10 h parados porque quem avisava era uma sessão do Claude
no PC, e ela caiu.

### Caderno do item: o que uma tentativa aprende fica para a próxima

A tentativa de um item de projeto que falha não deixa branch, e a pasta do job e o `/tmp` do sandbox não passam para o
job seguinte. Sem caderno, cada tentativa do item do DW3 navegava o boot do jogo do zero e perdia os endereços que a
anterior já tinha achado. O caderno fica na máquina do worker, em `<WORKER_DATA>/cadernos/projeto-<id>/item-<id>/`, e o
sandbox o vê em `/caderno`, para leitura e escrita (no modo processo, a própria pasta):

- `NOTAS.md`: o que o agente achou (endereços da RAM, cenas, entradas do controle, o que não funcionou). O começo dele
  (8 KB) vai no prompt do Coder e do Fixer, com o pedido de atualizá-lo antes de terminar.
- `states/`: save states do emulador, para começar da cena em vez do boot. O prompt lista os que existem.

Nada do caderno vai para o repositório (fica fora da pasta do job, e a guarda da entrada também tira da rodada uma cópia
de um save state), para as evidências do painel ou para o log: o save state tem a RAM do jogo, que vem da ROM. Passou de
`caderno.MAX_MB` (1024), o worker apaga os save states mais antigos até caber; as notas ficam. As notas (só
elas, até 32 mil caracteres) também vão ao orquestrador no fim de cada passo, como o artefato `NOTAS.md` do job: a próxima
tentativa que cair em outro worker as recebe no payload e as grava no caderno de lá, se o de lá não tiver uma versão mais
nova. Os save states ficam na máquina onde foram gravados. A nova tentativa
também recebe, do orquestrador, o fim do resumo do Coder e os últimos eventos da anterior (o erro, o tempo esgotado). Com a
visão ligada, a resposta do `ver_frame` avisa quando restam poucas chamadas no passo, para o agente gravar o save state e
anotar antes do teto. Resposta do modelo de visão sem texto é erro do `ver_frame`, com o motivo do fim e os tokens de saída (modelo que
não lê imagem, raciocínio que gastou o limite): o Revisor não toma o vazio como descrição. O caminho do quadro vale
relativo ao repositório do job (onde o agente roda) ou à pasta do job. A execução "visao" do passo diz o modelo, quantos
quadros vieram sem texto e os tokens de saída.

### Diagnóstico: por que parou e quanto tempo levou

Duas visões só de leitura (`orchestrator/app/diagnostico.py`). `GET /api/jobs/{id}/diagnostico` diz por que o job está
parado e quanto tempo levou cada passo. A espera na fila (da criação ao claim) aparece separada da execução, e os gates
trazem o tempo de cada grupo, inclusive dos reaproveitados. `GET /api/projetos/{id}/diagnostico` mostra os itens que não
terminaram e o motivo de cada um. Cada motivo tem um código e um texto:

- `rodando`: o passo está rodando.
- `fila`: o passo espera vaga, com quantos estão na frente.
- `maquina`: o job está preso à máquina que tem o checkout dele.
- `sem_worker`, `drenagem`, `disco`: nenhum worker pode pegar o passo.
- `vez`: o job espera a vez na fila de merge.
- `aprovacao`, `pergunta`: o job espera uma pessoa.
- `dependencia`, `espera_entrega`: o item espera outro item.
- `vaga_projeto`: o projeto já roda o máximo de itens juntos.
- `segurado`: o job parou no teto.
- `projeto`: o projeto não está executando.
- `terminou`: o item ou o job já terminou.

### Passagem entre etapas

O Coder e o Fixer fecham a resposta com uma seção `## Passagem`: cada arquivo mudado e o porquê, os comandos que
funcionaram para compilar, rodar e testar, os testes do item e os becos sem saída. O worker junta a isso o `git diff --stat`
do item e os comandos de build e teste que saíram sem erro na execução (`worker/vvbuilder_worker/passagem.py`; artefato
`passagem` do job). O orquestrador guarda as três últimas e as manda no pedido do Fixer seguinte, com o diff desde o ponto
comum com a principal, e no do Revisor. Gates e modelos não mudam. `GET /api/metricas/passagem?dias=14&repo=dono/repo`
compara, por passo, a mediana do tempo até a primeira edição e das leituras de arquivo, com e sem a passagem no prompt.
As execuções de antes são medidas pelos eventos guardados (a mesma regra para todas), com mediana e p90 do tempo até a
primeira edição, das leituras e da duração. Redirecionar para um log, `/tmp` ou `/dev/null` não conta como edição.
`GET /api/metricas/passagem/job/{id}` lista cada execução do job com a classe de cada chamada (leitura, edição, outro),
para conferir a regra contra o log.

### Projeto no workspace do VVPost, sem GitHub

Num repositório kind `vvpost` ([modo local](modo-local.md#repositório-pelo-vvpost-sem-github)) o orquestrador faz o
que no GitHub é da API: a principal fica num repositório bare dele, refeito da corrente de bundles do banco
(`principal_vvpost.py`, com o `git` da imagem). O backlog e o `vvbuilder.json` são lidos com `git show`, e o item
aprovado entra em squash por `git merge-tree --write-tree`, como o PR no GitHub, com a principal como único pai. A
principal nova vai para a corrente com origem `vvbuilder`, que os workers aplicam antes do passo seguinte e que o
workspace traz numa branch própria do VVBuilder (a principal, com o prefixo das branches do VVBuilder) (`GET /api/repos/{nome}/vvpost/principal`). Conflito com a principal segue o
caminho do 405/409 do GitHub: o item volta para a fila sobre a principal nova, sem contar como falha.

O projeto do zero começa com `POST /api/repos/vvpost` e `"vazio": true`: sem nenhum commit, o orquestrador grava o
commit inicial (um `.gitignore` e o README) e o projeto já tem de onde sair. Sem principal e sem `vazio`, criar o projeto
responde 409. Ficam só no GitHub o trem de merge, o ensaio do merge na espera da vez, a resolução do conflito no lugar do
PR e a divisão de item por PR.

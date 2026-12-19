## A esteira em arquivo: esteira.yaml

A esteira inteira de um cliente cabe num arquivo, como um workflow do GitHub Actions: para cada repositório, o que
dispara um job, as etapas em ordem, quem aprova o código, o que os sinais do VVCloud viram e quais agentes trabalham.
O lugar dele é o repositório de infraestrutura do cliente (no operador, `vvinfra/clientes/<cliente>/esteira.yaml`, que
o `up.sh` aplica); o `vvbuilder.json` de cada repositório continua dizendo como testar e subir aquele código.

```yaml
versao: 1
cliente: acme            # sem "cliente": os repositórios sem cliente (1x1 sem cadastro)
agentes:                   # opcional: agentes com nome (CLI, modelo, persona e mandato, que abrem cada prompt)
  dev-senior:
    cli: claude-code
    modelo: claude-opus-4-5
    persona: "Engenheira sênior .NET; mudanças pequenas."
    comunicacao: "Frases curtas para quem pediu, sem jargão; o detalhe técnico fica no PR."   # opcional
    escopo: "Só o backend; migration nova ou mudança de contrato pergunta antes."           # opcional
    entrega: "Um PR por issue, com teste da regra nova e a página do VVPost atualizada."     # opcional
    prompt_sistema: anexar   # opcional: o texto e o mandato no prompt de sistema da CLI (anexar, substituir ou cli)
telemetria:                # limites do VVCloud do cliente; quem aplica é o Terraform dele (extra_env), lendo este arquivo
  limites: {memoria: 0.85, rota_p95_ms: 800, consulta_lenta_ms: 300}
repositorios:
  - repo: acme/acme-api
    branch: develop                      # de onde saem os jobs e para onde vão os PRs
    gatilho: {issues: vvbuilder, quem_pode: [victorverdoodt]}   # etiqueta das issues que viram job (false = só pedido no painel) e quem pode pedir comentando
    vvpost: {projeto: acme}
    etapas:
      - desenvolver: {agente: dev-senior, correcoes: 2, revisao: automatica, score_minimo: 90}
      - staging: {vvcloud: acme, servico: api}
      - promover: main
      - aprovar: vvcloud
      - producao
    sinais:                              # o que o VVCloud avisa: analisar (agente) | alerta (direto para a operação) | ignorar
      ambientes: [production]
      incidente: analisar
      erro_de_log: analisar
      telemetria: {memoria: alerta, conexoes: alerta, rota_lenta: analisar, consulta_lenta: analisar, outros: ignorar}
      limite_por_dia: 10
      defeito: desenvolver               # issue com a etiqueta do gatilho, que vira job; "issue" = uma pessoa decide; "observar" = só no painel
      operacao: issue                    # issue de alerta com VVBUILDER_OPS_LABEL; "painel" = só no VVCloud
      agente: dev-senior
  - repo: acme/acme-app
    branch: develop
    etapas: [desenvolver, {promover: main}, {aprovar: {vvcloud: acme}}, tag]   # aprovar gera a tag
```

| Etapa | O que faz |
| --- | --- |
| `desenvolver` | Ticket ou pedido no painel → plano, código, gates com auto-correção, score e revisão do código. `agente` (um nome de `agentes` ou a CLI), `revisor` (o Revisor: um nome de `agentes`, a CLI, `auto` ou `off`), `revisor_passadas` (`1`, `2` ou `auto`), `correcoes` (0 a 5), `revisao` (`humana`, ou `automatica` com `score_minimo`) e `sem_produto` (`pedir`, `prototipar` ou `parar`: o que a esteira faz com o item de projeto que precisa de um produto para gravar e o projeto não tem repositório, página nem protótipo; ver **Recursos da entrega** em [Projetos](projetos.md)), `ferramentas` (as regras de ferramentas por etapa, abaixo) `relay_resumo` (o modelo do resumo da execução do relay, abaixo) e `modo` (`codigo` ou `documentacao`: o padrão dos pedidos que não dizem o modo; num repositório só de documentos, `documentacao` faz o pedido mudar só documentos, sem código nem testes); sem opções, valem as regras do painel |
| `staging` | A imagem do PR sobe em staging no app do VVCloud (`vvcloud`, `servico` do template), ou o workflow do próprio repositório roda com `ambiente=staging` (`github_actions`), ou a imagem do commit sobe no Deployment do cluster do cliente (`kubernetes`) ou no serviço do Amazon ECS dele (`aws_ecs`; os três abaixo) |
| `promover` | A branch de trabalho vai para a de produção por PR juntado; conflito vira o job "Juntar main na develop" |
| `aprovar` | Pedido de produção no painel do VVCloud (serviço: a imagem; app de celular: a versão, com notas e changelog), ou os revisores obrigatórios do environment do GitHub (`github_actions`), ou o painel do VVBuilder (`kubernetes` e `aws_ecs`) |
| `producao` | Serviço: a imagem aprovada sobe em produção (no Kubernetes, `{kubernetes: <cluster>, namespace}` diz onde; no ECS, `{aws_ecs: <conta>, cluster}`) |
| `tag` | App de celular: a versão nativa e a tag `vX.Y.Z-teste`, que dispara o workflow de release do repositório |

Só existem as sequências que o código sabe rodar (só o PR; serviço com ou sem deploy por branch; app de celular com
ou sem promoção e com ou sem aprovação); outra sequência é recusada com a lista das que valem. Cliente sem VVCloud fica
com `desenvolver` só (o VVBuilder entrega o PR e o CI dele faz o deploy), com o deploy pelo GitHub Actions dele, com o
Kubernetes dele ou com o ECS da conta AWS dele.

### Ferramentas por etapa

Em `desenvolver`, `ferramentas` diz que ferramentas cada etapa pode usar:

```yaml
- desenvolver:
    agente: acp-relay
    ferramentas:
      todos:    {bloquear: [install_plugins, app_settings]}
      plan:     {permitir: [leitura, "vvbuilder_pipeline_*"]}
      spec:     {permitir: [contrato, docs]}
      code:     {permitir: ["*"], bloquear: ["plugin:vvpost-prototipos/*"]}
      critique: {permitir: [leitura, execute_flow, execute_dry_run]}
```

- Chaves: `todos`, `plan`, `spec`, `code`, `fix`, `critique`, `analyze` e `conversa`; cada uma com `permitir` e/ou
  `bloquear`, listas de até 100 padrões de até 120 caracteres.
- Padrões: `*`; o nome de uma ferramenta do MCP do VVPost (`[a-z0-9_]`, com `*` em qualquer posição); os perfis
  `leitura`, `contrato` e `docs`; `plugin:<id>/*` ou `plugin:<id>/<comando>` (as ferramentas que o plugin contribui,
  `<namespace>_<comando>`: `plugin:vvpost-vvbuilder/*` casa com `vvbuilder_*`); e `relay:<tipo>` ou `relay:*` (as
  ações do chat no relay: listar, ler, buscar, escrever, trocar, rodar, mcp_listar, mcp_esquema, mcp_chamar).
- A regra de uma etapa: `permitir` é o da etapa, senão o de `todos`, senão nenhum (vale a tabela de hoje: o perfil do
  papel e os extras dele); `bloquear` é a união de `todos` e da etapa, e vence. `spec` sem regra própria usa a de
  `code`. A revisão em paralelo com os gates é o `critique`.
- O worker passa a regra ao MCP do VVPost no `--tools` (os itens de `permitir` e um `-` antes de cada `bloquear`),
  quando o MCP conhece curingas; com um MCP antigo, fica o perfil de hoje. Os itens `relay:` ficam com o orquestrador,
  que os confere nas ações do chat (ver **O relay** em [Agentes](agentes.md)).
- As ferramentas de um kit da camada do worker (o Blender do `vvpost-ferramenta-blender`, o OpenSCAD, o OpenFOAM...)
  seguem o `plugin:` do plugin que contribuiu o kit: `plugin:vvpost-ferramenta-blender/*` libera todas as do kit e
  `plugin:vvpost-ferramenta-blender/vv-blender` só essa; o `bloquear` vence. Ferramenta de plugin só entra liberada:
  sem regra, ou com um `permitir` sem `*` nem o `plugin:` do kit (só com `relay:`, nomes ou perfis do MCP do VVPost),
  nenhuma ferramenta de kit aparece nem roda, e o passo nem ganha o MCP `kit`. O kit.json diz de que plugin ele é
  (`"plugin": "vvpost-ferramenta-blender"`); kit sem `plugin` só entra por `*`. No relay, o chat as chama com `vvbuilder_call_step_tool`
  (`servidor: kit`, `ferramenta: executar`, `argumentos: {ferramenta, argumentos: [...]}`); o orquestrador confere a
  regra antes de repassar e o MCP `kit` do worker confere de novo. A etapa lista as liberadas em
  `acoes.ferramentas_do_passo.kits`. O que a ferramenta grava fica no repositório do job e vai na entrega; o `ler` do
  relay devolve uma imagem (png, jpg, webp, gif, até 1 MB) para o chat ver e, de outro binário, só o tamanho e o sha256.
  O `relay:rodar` é um shell: com ele liberado, o chat chama o binário do kit direto, sem a regra do plugin. Para valer
  a regra do kit, bloqueie `relay:rodar`.

```yaml
- desenvolver:
    agente: acp-relay
    ferramentas:
      code: {permitir: ["relay:*", "plugin:vvpost-ferramenta-blender/*"], bloquear: ["relay:rodar"]}
```

O `GET /api/esteira.yaml` devolve as regras como foram gravadas.

Um repositório da pasta do VVPost (o que o VVPost cadastrou pelo workspace, sem GitHub) entra no arquivo sem cliente
pelo nome, sem dono, e só com a etapa `desenvolver`: o arquivo exportado já o traz, e aplicar grava só as opções dessa
etapa (o projeto e a branch continuam os do workspace, e não há issues, deploy nem sinais):

```yaml
versao: 1
repositorios:
  - repo: dashzappts
    etapas:
      - desenvolver:
          ferramentas:
            code: {permitir: ["relay:*", "plugin:vvpost-ferramenta-blender/*"], bloquear: ["relay:rodar"]}
```

O arquivo é sempre inteiro. Colar só um trecho (como o `- desenvolver:` acima) volta com o exemplo de onde ele entra;
**Descartar** na aba Esteira traz de volta o que está gravado.

### Resumo da execução do relay

Em `desenvolver`, `relay_resumo` é o modelo (markdown, até 4000 caracteres) do bloco `resumo_md` que o chat do relay
mostra à pessoa em cada etapa (ver **O relay** em [Agentes](agentes.md)). O servidor preenche `{papel}`, `{etapa}` (o
passo), `{job}`, `{repo}`, `{linhas}` (uma linha de tabela por ação, as 30 últimas), `{arquivos}`, `{comandos}` (os 10
últimos, com ✅/❌) e `{tempo}` (desde o pegar); o placeholder desconhecido fica como está. Sem `relay_resumo`, vale o
padrão:

```yaml
- desenvolver:
    agente: acp-relay
    relay_resumo: |
      **Operador:** relay · {papel} · **Etapa:** {etapa} · **Job:** #{job} ({repo})

      | # | Ação | Alvo | Resultado | Tempo |
      | --- | --- | --- | --- | --- |
      {linhas}

      **Arquivos tocados:** {arquivos}
      **Comandos e testes:** {comandos}
      **Tempo na etapa:** {tempo}
```

O orquestrador manda o modelo no passo, e a fila do relay o guarda na tarefa quando o kit a publica.

### Deploy pelo GitHub Actions do repositório

Cliente sem VVCloud tem staging, promoção e produção pelo workflow do próprio repositório, com a aprovação pelo
environment do GitHub:

```yaml
    etapas:
      - desenvolver
      - staging: {github_actions: deploy.yml}     # branch: <outra> quando a de staging não é a de trabalho
      - promover: main
      - aprovar: {github_actions: production}     # o environment do GitHub; "aprovar" sozinho = production
      - producao
```

O workflow (`.github/workflows/deploy.yml`) aceita `workflow_dispatch` com dois inputs, `ambiente` (`staging` ou
`production`) e `sha` (o commit a publicar: faça o checkout dele), e o job de produção declara o environment:

```yaml
on:
  workflow_dispatch:
    inputs:
      ambiente: {required: true, type: choice, options: [staging, production]}
      sha: {required: true}
jobs:
  deploy:
    runs-on: ubuntu-latest
    environment: ${{ inputs.ambiente }}      # production com revisores obrigatórios
    steps:
      - uses: actions/checkout@v4
        with: {ref: "${{ inputs.sha }}"}
      # ... o deploy de sempre do repositório
```

O VVBuilder olha as duas branches a cada minuto. A primeira ponta vista só marca o ponto de partida (ligar a esteira não
publica o que já estava lá); cada commit novo vira um job do agente `github_actions` que dispara o workflow e acompanha a
execução. Staging de pé, a branch de staging vai para a de produção por um PR juntado (conflito vira o job que junta a
produção na staging). O commit novo na produção dispara o workflow com `ambiente=production`: enquanto os revisores do
environment não aprovam no GitHub, o job fica em **aguardando produção**, com o link da execução. Aprovado e concluído,
**no ar**; recusado no environment, **produção recusada**; qualquer outra falha, **deploy falhou**, e o Retomar do job
dispara o mesmo commit de novo.

O GitHub App do VVBuilder pede a permissão **Actions (escrita)** para disparar o workflow. Uma instalação feita antes
dela precisa aceitar a permissão nova (o GitHub avisa o dono da instalação); sem isso, o job falha dizendo o que fazer.

### Deploy no Kubernetes do cliente

Cliente com o próprio cluster: a imagem que o CI do repositório publica para cada commit sobe no Deployment de staging
e, aprovada no painel do VVBuilder, a mesma imagem sobe no de produção (o VVBuilder não faz build; promove a imagem
testada):

```yaml
    etapas:
      - desenvolver
      - staging: {kubernetes: acme-hml, namespace: acme, deployment: api, imagem: "ghcr.io/acme/api:{sha}"}
      - aprovar                                     # no painel do VVBuilder
      - producao: {kubernetes: acme-prod, namespace: acme}   # deployment e container: os do staging, se não mudarem
```

`imagem` leva `{sha}` (o commit inteiro) ou `{sha_curto}` (7 caracteres); `container` escolhe o contêiner quando o
Deployment tem mais de um; `branch` no staging, quando a branch vigiada não é a de trabalho. `acme-hml` e `acme-prod` são
clusters cadastrados no VVBuilder (`POST /api/connections/kubernetes` com `name`, `server`, `token`, `ca` em PEM e o
`client`): o VVBuilder confere com `GET /version` e guarda o token e a CA cifrados. A conta de serviço precisa só de
`get` e `patch` em `deployments` do namespace:

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: vvbuilder-deploy, namespace: acme}
rules: [{apiGroups: ["apps"], resources: ["deployments"], verbs: ["get", "patch"]}]
```

Cada commit novo na branch troca a imagem do Deployment de staging (o mesmo patch do `kubectl set image`) e o job do
agente `kubernetes` acompanha o rollout como o `kubectl rollout status`. Enquanto o CI ainda não publicou a imagem, o
Kubernetes tenta de novo sozinho; o prazo é o `progressDeadlineSeconds` do Deployment (ou 30 minutos). Staging no ar, o
job fica em **aguardando produção** e o painel aprova ou recusa (`POST /api/jobs/<id>/producao` com `aprovar`); um commit
novo que chega ao staging cancela o pedido anterior. Rollout que falha vira **deploy falhou** com as réplicas antigas
no ar, e o Retomar aplica a mesma imagem de novo. A primeira ponta vista da branch só marca o ponto de partida.

### Deploy no Amazon ECS do cliente

Cliente na AWS sem Kubernetes: o mesmo fluxo, num serviço do ECS (Fargate ou EC2). Cada commit registra uma revisão nova
da task definition do serviço com a imagem do commit (o resto da task definition fica igual) e aponta o serviço para
ela; o ECS faz o rollout e o VVBuilder o acompanha pelo deployment `PRIMARY`:

```yaml
    etapas:
      - desenvolver
      - staging: {aws_ecs: acme, cluster: acme-hml, servico: api, imagem: "123456789012.dkr.ecr.sa-east-1.amazonaws.com/api:{sha}"}
      - aprovar                                     # no painel do VVBuilder
      - producao: {aws_ecs: acme, cluster: acme-prod}   # servico e container: os do staging, se não mudarem
```

`acme` é a conta cadastrada no VVBuilder (`POST /api/connections/aws` com `name`, `region`, `access_key_id`,
`secret_access_key`, `session_token` para credencial temporária e o `client`): o VVBuilder confere com `ListClusters` e
guarda a chave cifrada. Staging e produção podem estar em contas diferentes. A chave (de preferência de um usuário IAM só
para isso) precisa de:

```json
{"Version": "2012-10-17", "Statement": [
  {"Effect": "Allow", "Action": ["ecs:DescribeServices", "ecs:UpdateService"],
   "Resource": "arn:aws:ecs:sa-east-1:123456789012:service/acme-*/api"},
  {"Effect": "Allow", "Action": ["ecs:DescribeTaskDefinition", "ecs:RegisterTaskDefinition", "ecs:ListClusters"], "Resource": "*"},
  {"Effect": "Allow", "Action": "iam:PassRole", "Resource": ["arn:aws:iam::123456789012:role/api-task", "arn:aws:iam::123456789012:role/api-exec"]}]}
```

Com o circuit breaker do ECS ligado no serviço (`deploymentCircuitBreaker` com `rollback`), o rollout que não fica de pé
volta sozinho à revisão anterior e o job vira **deploy falhou** dizendo isso; sem ele, o prazo é de 30 minutos. A
assinatura das chamadas é a SigV4, feita pelo próprio VVBuilder (sem SDK da AWS).

### Os sinais do VVCloud

Os `sinais` (com `staging` ou, no app de celular, com `aprovar` no VVCloud, onde só o erro de log chega) são a regra de cada cliente para o que o VVCloud avisa. Para incidente, erro de log e
cada tipo de alerta da telemetria (`fora_do_ar`, `lentidao`, `memoria`, `conexoes`, `bloqueios`, `consulta_longa`,
`consulta_lenta`, `rota_lenta`, `rota_com_erros`; `outros` vale para os que não aparecem): `analisar` (o agente lê o
sinal e o código e responde defeito, operação ou nada), `alerta` (vai direto para a operação, sem agente) ou `ignorar`
(fica só no painel do VVCloud). `ambientes` limita aos ambientes que contam, `limite_por_dia` segura um ambiente doente,
`defeito` diz se o defeito vira desenvolvimento (issue com a etiqueta do gatilho) ou só uma issue para uma pessoa
decidir, e `operacao` se o problema de infra vira issue de alerta (`VVBUILDER_OPS_LABEL`) ou fica no painel do VVCloud.
Os dois aceitam `observar`: o agente analisa como sempre, mas nada abre no GitHub; o job fica como **observado** no
bloco **Espera você** do painel, com o que abriria, e **Abrir agora** abre a issue como `desenvolver` (ou alerta) faria.
Serve para ligar os sinais de um cliente novo e ver por uns dias o que o agente decidiria antes de deixar abrir sozinho.
O bloco `telemetria.limites` do cliente diz quando a telemetria do VVCloud abre um alerta (`lentidao_ms`, `memoria`,
`conexoes`, `bloqueios`, `consulta_longa_s`, `consulta_lenta_ms`, `consulta_lenta_execucoes`, `rota_p95_ms`,
`rota_erros`, `rota_min_requisicoes`, `intervalo_s`, as `VVCLOUD_TELEMETRY_*` do VVCloud) e quando a guarda
depois do deploy volta para o anterior (`reverter_min`, 15 minutos de observação, 0 desliga; `reverter_erros`, 5 erros
de log novos; `reverter_fator`, 2 vezes o 5xx ou o p95 de antes; as `VVCLOUD_DEPLOY_GUARD_*`): o VVBuilder valida e guarda,
e o Terraform do VVCloud do cliente lê o mesmo arquivo e os aplica. Um alerta que chega com outro limite (o apply
não rodou, ou alguém mudou a variável à mão) avisa no log e no job da análise qual limite o VVCloud usou e qual a
esteira diz. O modelo vai para a CLI
(`--model`/`-m`) e a persona abre o prompt dos passos plan, code, fix (agente de `desenvolver`) e analyze (agente dos
`sinais`); quem escolhe outra CLI no painel para um job roda a CLI pura. O mandato (`comunicacao`, `escopo` e
`entrega`, até 1500 caracteres cada, todos opcionais) vem logo depois da persona, cada um numa seção: como o agente fala
com quem pediu (a confirmação e a pergunta do Planner saem dele), o que é e o que não é dele, e como ele entrega. Fica no
começo fixo do prompt, igual em todos os passos, para o cache do provedor aproveitar.

Com `prompt_sistema`, a persona, o mandato e o texto `sistema` (até 20000 caracteres) saem do pedido e vão para o prompt
de sistema da CLI, e o pedido fica só com o trabalho. `anexar` soma ao prompt da CLI; `substituir` troca o prompt da CLI
inteiro e exige o `sistema`, porque sem ele o agente perderia a orientação de código da CLI sem ganhar outra. Cada CLI
recebe do jeito dela:

| CLI | substituir | anexar |
| --- | --- | --- |
| Claude Code | `--system-prompt-file` | `--append-system-prompt-file` |
| Codex | `-c model_instructions_file=<arquivo>` | `-c developer_instructions=<texto>` |
| Gemini | `GEMINI_SYSTEM_MD=<arquivo>` | no começo do pedido (o Gemini não anexa) |
| OpenCode | `prompt` do agente `build` na configuração da execução | mais um arquivo em `instructions` |
| ACP (Copilot e outras) | no começo do pedido | no começo do pedido |

Quando o texto vai no começo do pedido, o log do passo diz. O arquivo fica na pasta do worker, fora do repositório. Sem
`prompt_sistema`, a persona e o mandato abrem o pedido, como antes.

No Claude Code, o `code` e o `fix` rodam por padrão com o prompt próprio do Coder (`orchestrator/app/prompts/sistema_coder.md`)
no lugar do prompt de código da CLI: na [bancada](benchmark.md#bancada-do-prompt-de-sistema-do-coder) ele acertou o mesmo
e custou 11% menos. Vale quando o agente não declara `anexar` nem `substituir`; `prompt_sistema: cli` fica com o prompt da
CLI (sem `sistema`), e o mecanismo `sistema_coder` desliga para um repositório ou uma rodada do benchmark.

```sh
curl -s '<VVBUILDER>/api/esteira.yaml?cliente=acme' > esteira.yaml               # a esteira que vale hoje, explicada
curl -X PUT '<VVBUILDER>/api/esteira?simular=true' --data-binary @esteira.yaml     # o que mudaria, sem gravar
curl -X PUT '<VVBUILDER>/api/esteira' --data-binary @esteira.yaml                  # aplica, tudo ou nada
curl -s '<VVBUILDER>/api/esteira/regras?repo=dash'                                # as regras para montar a esteira
```

`GET /api/esteira/regras` só lê: devolve o formato do `desenvolver` com o que cada opção faz, as etapas com o papel e as
instruções de cada uma, os perfis de ferramentas, os plugins que têm ferramenta num worker online (com o `plugin:<id>/*`
que os libera e as etapas em que a regra do repositório já os libera) e a esteira que vale para o repositório. É dele que
o `iniciar-projeto` do plugin do VVBuilder no VVPost monta a esteira do objetivo quando o repositório ainda não tem uma.

Aplicar grava os campos de cada repositório (os mesmos do `PATCH /api/repos/{id}`), liga ou desliga o gatilho de
issues e cadastra o repositório que ainda não está no VVBuilder, se uma conexão do GitHub do cliente o enxerga. O que é
do cliente e não está no arquivo fica como está e sai em `fora_do_arquivo`. Exportar e aplicar de novo não muda nada;
cada etapa sai explicada num comentário. JSON também vale (é YAML).

## Plugins por etapa

Abra **VVBuilder → Configuração → Esteira** e escolha o repositório. Em um fluxo com o conector VVBuilder, **Plugins por etapa** abre esse mesmo editor. As regras são compartilhadas pelas execuções do repositório. A seleção de uma etapa não a adiciona ao fluxo.

O catálogo mostra plugins anunciados por workers online. Marcar uma ferramenta altera a lista de permissões MCP da etapa. Bloqueios gerais prevalecem e a especificação herda as permissões de código enquanto não tiver regra própria.

Em Código e Correção, **Exigir** adiciona uma operação após o agente. Escreva um argumento por linha. O worker isolado executa as operações em ordem e verifica o arquivo opcional. Falta da ferramenta, saída diferente de zero ou arquivo ausente ou vazio impedem a conclusão. A validação confere a configuração sem executar as ferramentas.

**Pedir minha aprovação** pausa antes da etapa. Volte à Esteira do repositório para aprovar ou recusar. O agente de relay segue o pareamento do projeto.

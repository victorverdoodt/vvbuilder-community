## Mais de uma réplica do orquestrador

O orquestrador pode rodar em várias réplicas sobre o mesmo Postgres, atrás de um balanceador (painel, API dos workers e
webhooks em qualquer uma). `orchestrator/app/replicas.py` divide o trabalho:

- **Cada job tem uma réplica dona** (`jobs.driver`), que conduz o grafo, a análise de log ou o deploy e renova o sinal
  (`driver_seen`) a cada poucos segundos. Job esperando aprovação ou o VVCloud fica sem dono: a decisão ou o aviso que
  chega em qualquer réplica o retoma ali.
- **Um líder** (lock consultivo do Postgres numa conexão própria) roda o que não pode ir em dobro: a consulta das fontes
  de tickets e das branches, o reaper dos leases dos passos, o exportador do Langfuse e a **adoção dos jobs órfãos**.
  Réplica sem sinal por mais de `replicas.LEASE_S` (padrão 30 s) perde os jobs: o líder retoma cada um do
  último checkpoint em outra réplica; deploy que parou no meio fica como "deploy falhou", para refazer. Líder que
  congela com a conexão aberta tem a conexão encerrada pela próxima réplica, que assume.
- **Avisos pelo Postgres** (LISTEN/NOTIFY): o passo que muda de status acorda na hora a réplica que espera por ele, em
  vez da consulta a cada segundo (sobrou uma consulta a cada 5 s como rede de segurança); o webhook de push que cai numa
  réplica qualquer acorda a consulta das branches no líder.
- A réplica que volta de um congelamento vê que perdeu o job e para de conduzi-lo antes do passo seguinte; os passos
  têm chave única por job, então nada roda em dobro.

O nome da réplica é `VVBUILDER_REPLICA` (padrão: o hostname do contêiner). O painel mostra as réplicas, o líder e
quantos jobs cada uma conduz em **Regras → Máquinas** quando há mais de uma. O Compose deste repositório sobe uma réplica.

## Adicionar uma máquina (worker em outra máquina)

No painel, **Regras → Máquinas → Adicionar máquina** gera um código de uso único (vale 30 minutos) e o
comando para colar na máquina nova:

```sh
curl -fsSL https://vvbuilder.cliente.com/builder/install | sh -s ABCD-2345
```

O script instala o Docker se faltar, usa o código para pegar o login de leitura do registro, baixa a imagem
do worker (`VVBUILDER_WORKER_IMAGE`) e sobe o contêiner `vvbuilder-worker` com o volume `vvbuilder-worker`.
Não há `.env` nem configuração na máquina:

- **mTLS:** o worker gera a própria chave (P-256) e manda só o CSR com o código. O orquestrador assina um
  certificado de cliente de 30 dias com a CA do VVBuilder (criada na primeira subida, chave cifrada no banco).
  Daí em diante a máquina fala só pela porta mTLS (`VVBUILDER_MTLS_URL`, padrão `:8443`), que confere o
  certificado e o número de série no banco. **Revogar** no painel corta na hora, e o certificado se renova
  sozinho quando faltam 10 dias. A troca de chaves do canal é a híbrida pós-quântica (X25519MLKEM768) quando os dois
  lados têm OpenSSL 3.5: o orquestrador e a imagem do worker sobre o Debian trixie têm. O worker diz o OpenSSL dele no
  heartbeat e Máquinas mostra "canal pós-quântico" ou "canal só clássico" (máquina com a imagem antiga: rode o
  instalador de novo). `node scripts/pq-check.mjs <host:porta>` confere um servidor e `--python` o Python da máquina;
- **credenciais dos agentes:** um worker que já roda cifra as credenciais para as chaves da máquina nova: o envelope
  v2 junta X25519 e ML-KEM-768 no HKDF (AES-256-GCM), para quem guardar o envelope hoje não abrir depois com um
  computador quântico; máquina pareada sem a chave ML-KEM recebe o v1 (só X25519). O orquestrador só repassa o envelope e o apaga quando ela confirma, então
  as credenciais continuam só no execution plane;
- **tenant:** a máquina audita na trilha central, segue a política do agente e o MCP do VVPost entra no Control Plane
  como o worker do servidor, sem levar o segredo do client. Ela pede ao orquestrador, pelo canal mTLS, um access token
  curto (`GET /api/worker/tenant/token`; o orquestrador faz o client credentials com `TENANT_WORKER_CLIENT_SECRET`, que
  fica só no servidor) e fala com o Control Plane pela **ponte**: o worker abre o `localhost:8080` dele (e o dos
  sandboxes, pelo encaminhamento), que leva a `/api/worker/tenant/cp/...` no orquestrador e daí ao Control Plane da rede
  do servidor, só a API (`/api/v1/*` e `/healthz`) e com o token de quem chamou. Revogar a máquina corta o tenant junto.
  Com o Control Plane público (`MACHINE_TENANT_CP_URL` no `.env`), a máquina fala direto com ele e só o token vem do
  orquestrador. Pela ponte, o contrato roda no CLI local, porque o Execution Runner fica no servidor e não alcança a
  aplicação que sobe na máquina. Sem o tenant no orquestrador, a máquina roda sem tenant.

**Login na frente do painel (oauth2-proxy, SSO):** a máquina nova chama três rotas antes de ter certificado:
`GET /builder/install`, `POST /builder/registry` e `POST /api/worker/enroll`. Elas precisam ficar fora do login (no
oauth2-proxy, `OAUTH2_PROXY_SKIP_AUTH_ROUTES=GET=^/builder/install$,POST=^/builder/registry$,POST=^/api/worker/enroll$`,
somadas às que já estejam lá), porque o código de uso único e o CSR já as protegem. Com o login na frente, o proxy
responde 302 ou 401 e o pareamento falha sem explicar. Ao gerar o código, o painel chama as três pelo
`VVBUILDER_PUBLIC_URL`, como a máquina nova faria, e mostra um aviso com as que foram desviadas.

**Imagem no registro do VVCloud:** no painel do VVCloud, aba Registro, crie um robô de envio e um de leitura
com o prefixo `vvbuilder/`. Faça `docker login` com o de envio e rode `scripts/publish-worker.sh
registro.cliente.com/vvbuilder/worker 1`. No `.env` do VVBuilder, ponha a imagem em `VVBUILDER_WORKER_IMAGE` e
o robô de leitura em `VVBUILDER_REGISTRY_USER`/`VVBUILDER_REGISTRY_PASSWORD`.

Cada job fica na máquina que pegou o primeiro passo (o checkout e o diff estão no disco dela) enquanto ela der sinal,
e repositórios de exemplo só rodam em quem os tem. O ping do log de cada passo é o **lease** dele
(`orchestrator/app/leases.py`). O passo sem sinal há mais de `leases.LEASE_S` (padrão 90 s) não volta para a fila
sozinho: o silêncio não prova que o agente parou, e ele fica em **estado desconhecido** (veja abaixo) até haver prova.
Com a prova ele volta para a fila, e depois de `leases.MAX_ATTEMPTS` (padrão 3) tentativas falha. Se a máquina do job
sumiu e o passo foi provado parado, outra pega o passo e refaz a pasta do **checkpoint** que o worker grava depois do código, de cada correção e da entrega (a base e o patch do
que o agente fez, com o merge em andamento, ou o commit entregue). O worker antigo, se voltar, é avisado no ping
(`lost`) e para; o resultado dele é recusado (409). Rodar o comando de novo sem código atualiza a imagem e
mantém o pareamento. A máquina só faz chamadas de saída e não abre porta.

### A ordem da fila

Quando uma máquina pede trabalho (`POST /api/worker/claim`), o passo que sai é escolhido nesta ordem
(`api_worker.ORDEM`):

1. Deploy, release e tag do app passam na frente de tudo.
2. **Fila justa entre clientes:** a vaga vai ao cliente com menos passos rodando. Um cliente com a fila cheia não segura
   os outros: o passo de um cliente que não tem nada rodando sai antes do quinto passo de quem já tem quatro.
3. A prioridade do passo (documentação e conversa, análise, Revisor, correção, o resto) e a chegada.

Sem clientes cadastrados (uma instalação só), todos empatam no passo 2 e a ordem é só a do passo e da chegada. A fila
do painel (`GET /api/queue`) e o "por que não começou" do diagnóstico (quantos passos na frente) usam a mesma ordem. A
camada global da esteira que se ajusta (`fila_sombra.py`) segue em sombra ao lado dela.

### Recuperação só com prova

Três regras (`orchestrator/app/parada.py`, vindas do Orca):

- **Silêncio ou tempo esgotado não provam que o agente parou.** O passo sem sinal fica em estado desconhecido
  (`tasks.desconhecido_em`) e continua ocupando o lugar: nenhum outro passo do job é pego por uma máquina, e o Retomar
  recusa (409) enquanto ele estiver lá. O tempo limite do grafo cancela o passo, e a parada só conta quando o worker
  confirma.
- **Parada sem confirmação vira desconhecido.** Todo cancelamento de um passo que rodava marca a parada como pedida.
  O passo sai do desconhecido só com prova: o ping do mesmo worker volta (o passo continua), o worker reinicia (o boot
  limpa os sandboxes e devolve os passos dele), o heartbeat da máquina viva lista os passos que ela roda e este não
  está, o worker termina o passo cancelado, ou uma pessoa confirma em `POST /api/tasks/{id}/parou`.
  `GET /api/tasks/desconhecidos` lista os que esperam.
- **Três falhas de início na mesma cadeia abrem um disjuntor que só a pessoa reabre.** Falha de início é a tentativa
  que acaba antes de `parada.INICIO_S` (300 s) depois do claim, por morte provada do worker ou erro de
  infraestrutura (o worker marca `infraestrutura:`), ou a credencial do repositório que falha no claim. A cota do
  provedor e o erro do código do job não contam. A cadeia é o item do projeto (de job em job), a agenda (os disparos dela) ou o job; o passo ignora
  os sufixos de repetição (`-c2`, `-t1`). Aberto, nada da cadeia é despachado, o item do projeto para e o job parado
  escala para o dono. Reabrem: o Retomar do job no painel, o Retomar do projeto ou
  `POST /api/disjuntores/{id}/reabrir`; o Retomar automático do job parado não reabre. `GET /api/disjuntores` lista os
  abertos.

### Jobs agendados

Uma agenda é um prompt com uma expressão cron num repositório, que vira job pela entrada de tickets
(`orchestrator/app/agenda.py`): no horário, o líder cria o job pelo mesmo caminho das issues, com as regras da aba
"Agentes e regras" e o grafo de sempre. Serve o que ninguém abre como issue: as dependências à noite e a varredura de
testes instáveis (`GET /api/agendas/modelos` traz os dois, que nunca pulam um teste para ficar verde).

- **Cron de cinco campos** no fuso da agenda (padrão `America/Sao_Paulo`), com listas, faixas, passos e os atalhos
  `@hourly`, `@daily`, `@nightly` (03:00), `@weekly` e `@monthly`. `GET /api/agendas/cron?expr=` mostra as próximas
  voltas antes de gravar.
- **Uma volta, um job.** O horário vencido é o `external_id` do ticket (`agenda:AAAA-MM-DDTHH:MM`), então a mesma volta
  não cria dois jobs nem com duas réplicas. Horários perdidos com o orquestrador fora viram um disparo só; criar,
  mudar o cron ou religar a agenda conta a próxima volta a partir de agora.
- **O disparo respeita a recuperação só com prova.** A agenda pula, e registra o motivo em
  `GET /api/agendas/{id}/disparos`, quando o disjuntor da cadeia dela está aberto (os jobs da agenda são a cadeia
  `agenda-<id>`: três falhas de início seguidas param os disparos até a pessoa reabrir), quando um passo de um job dela
  está em estado desconhecido, e quando o job do disparo anterior ainda não terminou. `POST /api/agendas/{id}/disparar`
  dispara fora do horário com as mesmas regras (409 com o motivo quando pula).

As rotas: `GET`/`POST /api/agendas`, `PATCH`/`DELETE /api/agendas/{id}`. Apagar a agenda mantém os jobs que ela criou.

### Webhook de "espera você"

Quando a execução precisa de você, o orquestrador chama um webhook seu com o link para ela
(`orchestrator/app/webhook_espera.py`). É genérico: serve ao Discord, ao Slack, ao ntfy (aviso no celular), ao
Telegram, a um bot próprio ou a qualquer serviço que receba um webhook. A configuração fica no banco
(`PUT /api/webhook-espera`), sem reiniciar nada:

```json
{"url": "https://ntfy.sh/vvbuilder-<algo-aleatorio>", "metodo": "POST", "cabecalhos": {"Title": "VVBuilder"},
 "corpo": "{{texto}} {{link}}", "link": "http://192.168.0.5:8090"}
```

- **url** e **cabecalhos** ficam cifrados com a `VVBUILDER_SECRET_KEY` (às vezes levam o token, como o do bot do
  Telegram); a leitura devolve só o servidor e os nomes dos cabeçalhos. Gravar sem eles mantém os de antes.
- **corpo** é um modelo com `{{titulo}}`, `{{texto}}`, `{{link}}`, `{{job}}` e `{{tipo}}`; cada valor entra escapado
  para uma string JSON, então o modelo JSON segue válido (Telegram:
  `{"chat_id": 123, "text": "{{titulo}}\n{{texto}}\n{{link}}"}`). Sem modelo, o corpo é JSON com `evento`
  (`espera_voce`), `tipo`, `job`, `titulo`, `texto` e `link`, mais `content` e `text`, que o Discord e o Slack leem. O
  `Content-Type` é `application/json`, a não ser que os cabeçalhos digam outro.
- **link** é o endereço do painel que o celular alcança (padrão: `VVBUILDER_PUBLIC_URL`); no modo local o `localhost`
  não abre fora da máquina, então ali vai o IP dela na rede ou o endereço de um túnel. **ligado** desliga sem apagar.

O que dispara: a pergunta do Planner (`awaiting_answer`; cada pergunta nova é outro disparo), a entrega esperando a
revisão (`awaiting_approval`; de novo depois de um pedido de mudança), o deploy em produção esperando o ok
(`awaiting_production`) e o alerta do job parado que chamou o dono (teto, cota, nota, worker fora). Uma vez por espera:
o líder confere de 20 em 20 s, e reiniciar ou ter outra réplica não repete. A execução com uma pessoa no terminal
(Assumir) não dispara, e a espera que já existia quando o webhook foi ligado só fica gravada. O texto leva o número, o
título e o que a execução precisa, nunca a pergunta, o diff nem o que o agente escreveu.

`GET /api/webhook-espera` mostra a configuração e os últimos 20 disparos, com o erro de entrega;
`POST /api/webhook-espera/teste` dispara um aviso de teste; `DELETE /api/webhook-espera` apaga.

### Vigia local do worker

O orquestrador não alcança a máquina do worker. Quando um job para sem worker no ar, ou com um passo em estado
desconhecido, e o worker não volta em `alerta_worker_espera_min`, ele pede o reinício (que é a prova de parada dos
passos daquele worker). Quem reinicia é o vigia local,
`scripts/vigia-worker.sh`, que roda na máquina do worker: a cada minuto ele lê o pedido e faz `docker restart` do mesmo
contêiner, uma vez por pedido, e avisa o orquestrador. Ele não atualiza a imagem, não apaga imagem nem volume e não
mexe no Docker Desktop nem no WSL. O worker com drenagem fixa (parado de propósito) não ganha pedido. Depois de
`alerta_worker_reinicios_max` pedidos sem o worker voltar, o dono é chamado.

O vigia não guarda segredo. Ele fala com o orquestrador pela API dos workers (`GET /api/worker/recuperacao` e
`POST /api/worker/recuperacao/feito`), de dentro do contêiner do worker (`docker exec <contêiner> python3`), com a
credencial que o worker já tem: o certificado mTLS da máquina pareada ou o token do worker do Compose. A máquina pareada
só lê e marca o próprio pedido. O painel público fica atrás do login (oauth2-proxy), então as rotas do painel
(`/api/workers/<nome>/recuperacao`) só servem de reserva, quando `VVBUILDER_VIGIA_CURL` traz o acesso a ele. Se o
`docker exec` falha (o contêiner travado ou parado) e não há reserva, o vigia só registra e tenta na volta seguinte.

Para instalar numa máquina com Docker e bash (Linux, ou Git Bash no Windows):

1. Se o contêiner não se chama `vvbuilder-worker`, defina `VVBUILDER_VIGIA_CONTAINER`. Nada mais é preciso: o nome do
   worker e o endereço do orquestrador vêm do próprio contêiner. (Para a reserva pelo painel, `VVBUILDER_URL`,
   `WORKER_NAME` e `VVBUILDER_VIGIA_CURL`.)
2. Teste uma volta: `bash scripts/vigia-worker.sh --uma-vez` (sem pedido, não faz nada; o `docker exec` lê o pedido).
3. Deixe rodando:
   - Windows: no Agendador de Tarefas, uma tarefa "Ao fazer logon" que roda
     `"C:\Program Files\Git\bin\bash.exe" -lc "cd /e/Repos/vvbuilder && scripts/vigia-worker.sh"` (o caminho do clone
     da sua máquina), com "Executar estando o usuário conectado ou não" e "Se a tarefa falhar, reiniciar a cada 1 minuto".
     O usuário da tarefa precisa poder usar o `docker`.
   - Linux: um serviço do systemd com `ExecStart=/caminho/do/clone/scripts/vigia-worker.sh` e `Restart=always`, num
     usuário do grupo `docker`.
4. Confira no log do orquestrador (fonte `workers`) o "reiniciou o contêiner" depois de um pedido.

O contêiner instalado pelo comando de pareamento já tem `--restart unless-stopped`: o processo que cai volta sozinho.
O vigia cobre o processo que fica de pé sem dar sinal.

## Repositório no GitLab

O código pode estar no GitLab (gitlab.com ou self-managed), não só no GitHub. A conexão é a mesma das issues do GitLab
(`POST /api/connections/gitlab` com `base_url` e um token de acesso pessoal, de grupo ou de projeto com o escopo `api`,
cifrado no banco). Com ela, `POST /api/repos/gitlab` cadastra o projeto:

```json
{"connection_id": 3, "projeto": "acme/web/api", "issues_label": "vvbuilder"}
```

O VVBuilder confere na API que o token vê o projeto e pode escrever nele (Developer ou acima), grava a branch padrão e
o endereço de clone e liga as issues com a etiqueta como fonte de tickets (`issues_label: null` deixa sem). O worker
clona e envia a branch do job com o mesmo token, que vai só na resposta do passo, num cabeçalho do git com o usuário
`oauth2`, como o token de instalação do GitHub. A entrega abre o merge request da branch do job para a principal, com
`Closes #N` quando a issue de origem é do mesmo projeto (o GitLab fecha a issue no merge) e as capturas pelo endereço
`/-/raw/` do GitLab; o job retomado reaproveita o merge request aberto da mesma branch. Fontes do Jira e do Linear
também cabem num repositório do GitLab.

Ainda só no GitHub: a esteira em arquivo (`esteira.yaml`), o deploy pelas etapas, a continuação por comentário no PR e
os projetos com o merge pelo VVBuilder.

## Tenant como código

`tenant/tenant.json` diz o que o tenant tem: política da organização, projetos (com a política do
agente), vínculos de segredo do broker, quem é Developer e o runner de cada projeto. O serviço
`tenant-setup` aplica isso a cada `up`, de forma idempotente, com um client de serviço do Keycloak
que tem `VVPost.Admin`. O realm do Keycloak está em `tenant/keycloak/vvbuilder-realm.json` (usuários
`admin@`, `dev@` e `auditor@vvbuilder.local`). Segredos dos clients e senhas vêm do `.env` (placeholders `${...}`
do Keycloak), gerados pelo `./setup.sh`.

Sem o tenant (`TENANT_ENABLED=false`), os gates rodam pelo CLI local do VVPost e não há política nem
auditoria central.

## Versão do app de celular

Num app Capacitor (Android + iOS), ligue a versão com a branch de produção: na aba **Repositórios**, coluna **Versão do
app**, ou `PATCH /api/repos/{id}` com `{"mobile_release": {"branch": "main", "vvcloud_app": "acme"}}` (`{}` desliga).
O app não roda no VVCloud, então o repositório não tem app do VVCloud próprio: o PR de cada job entra na branch
principal (a develop) e ela é promovida para a branch de produção logo depois da entrega, com o mesmo tratamento de
conflito do deploy por branch. Commit que chega na develop por fora de um job (PR juntado à mão, push direto) também é
promovido: a cada minuto o VVBuilder lê a ponta da develop e junta um PR develop → produção (a primeira ponta vista só
marca o ponto de partida). A cada minuto o VVBuilder lê a ponta da branch de produção; commit novo vira um job
"Versão do app", sem agente. A develop e as outras branches não geram versão, e o primeiro commit visto só marca o
ponto de partida.

Com `vvcloud_app`, a versão passa pela mesma aprovação da API e do backoffice: o worker calcula a versão e abre o
pedido de produção nesse app do VVCloud, sem imagem, com `releases` (repositório, commit, tag, versão, build e notas) e
o changelog desde a última versão. O painel do VVCloud mostra "Versões do app" no card de aprovação; pedidos pendentes
se juntam como os outros, e só o commit mais novo vira tag. Aprovado (aviso `deploy.finished`), o worker envia a tag;
recusado, o job fecha sem tag. Sem `vvcloud_app`, a tag sai direto.

Para a tag, o worker pega a maior versão entre as tags `vX.Y.Z`/`vX.Y.Z-teste` e a `versionName` do Android, soma 1 no
patch (a versão mostrada no pedido aprovado vale, se ainda for maior), grava `versionCode`/`versionName` e
`CURRENT_PROJECT_VERSION`/`MARKETING_VERSION` (build `X*10000 + Y*100 + Z`, como o `scripts/release.mjs` do app) num
commit fora das branches, sobre o commit da main, e envia só a tag anotada `vX.Y.Z-teste`, com os títulos dos commits
desde a última versão como notas (até 500 caracteres). A main não ganha commit. A tag dispara o workflow de release do
repositório, que gera os artefatos com os certificados e as contas das lojas guardados nos secrets do GitHub e segue o
fluxo dele. Job refeito acha a tag que já saiu para o mesmo commit e não cria outra; job aprovado e refeito só envia a tag.

### Android na Play pelo worker (sem o GitHub Actions)

Com `play_cliente` e `play_cofre` no `mobile_release` (ex.: `{"branch": "main", "vvcloud_app": "acme",
"play_cliente": "parceira", "play_cofre": "https://cofre.<domínio>"}`), o mesmo job continua depois da tag com o
passo `app_play`: o worker gera os AABs dos apps de `lojas.android` do `vvbuilder.json` naquela tag, assina e envia ao
teste interno da Play, com o mapping do R8. `POST /api/repos/{id}/play` com `{"tag": "vX.Y.Z-teste"}` (ou
`{"ref": "<sha>"}`, e `apps` para escolher) refaz o envio pelo botão.

Com a esteira em arquivo (`esteira.yaml`), as chaves vão na etapa `tag`, senão o próximo aplicar as apaga:
`- tag: {play: {cliente: parceira, cofre: "https://cofre.<domínio>"}}` (`role` e `kv` opcionais).

O build do AAB precisa de um Docker x86_64: o aapt2 que o plugin do Android baixa só existe para ele. Num worker ARM
(o operador na Ampere) o passo falha antes de começar, a não ser que a emulação x86 esteja registrada no host
(qemu-user/binfmt), quando o build vai em `linux/amd64`, mais devagar. O `app_play` fica na faixa de um worker x86_64.

```json
"lojas": {"android": [
  {"app": "acme_gestacao", "comando": ["bash", "scripts/aab.sh", "gestacao"], "pacote": "com.exemplo.acme"},
  {"app": "acme_fit", "comando": ["bash", "scripts/aab.sh", "fit"], "pacote": "com.exemplo.fit.teste",
   "versionCode": "play", "assinaturaDe": "acme_gestacao"}
]}
```

- **Segredos:** o worker entra no cofre de lojas do VVCloud com o robô `vvbuilder` do realm de `play_cliente` (o mesmo
  login dos deploys) em `auth/agente/login` (`vvcloud_agent_access` no vvinfra) e lê `secret/data/lojas/production`
  por 15 minutos: `Apps:<app>:Android:{Pacote|ApplicationId,Keystore,KeystoreSenha,KeyAlias,KeySenha}`,
  `Apps:<app>:{Nome,Api:Url,Conta}` e `Contas:<conta>:Play:Credenciais`. Sem keystore própria, vale a de `assinaturaDe`.
- **Build sem segredo:** um `docker buildx build` do commit (`git archive`), com Node 22, JDK 21 e Android SDK 36 numa
  etapa em cache. O comando recebe só `APP_ID`, `APP_NOME`, `APP_API`, `APP_VERSION_CODE` e `APP_TESTE` e deixa
  `.vvbuilder-aab/app.aab` (sem assinatura) e `.vvbuilder-aab/mapping.txt`; nada mais sai do build.
- **Assinatura e envio no worker:** `jarsigner` do JDK do worker com a keystore num arquivo temporário, e a API da
  Play (edição: bundle, `deobfuscationFiles`, trilha `internal`, commit) com a conta de serviço. `versionCode`:
  `gradle` (padrão) usa o da tag; `play`, o maior da Play + 1.

## Capturas de tela como evidência

Em mudança de tela (o backoffice, o app), o agente pede as capturas que provam o resultado em
`.vvbuilder/capturas.json`, um arquivo que o git do job ignora e que nunca entra no commit:

```json
{"capturas": [
  {"nome": "filtro-pacientes", "descricao": "Lista filtrada por nome", "caminho": "/pacientes?busca=ana",
   "dispositivo": "desktop", "elemento": "[data-testid=lista-pacientes]", "esperar": "text=Ana",
   "acoes": [{"clicar": "text=Filtros"}, {"preencher": ["#busca", "ana"]}],
   "sessionStorage": {"refreshToken": "teste"},
   "respostas": [{"url": "**/pacientes*", "metodo": "GET", "json": {"itens": []}}]}
]}
```

Nos gates, com a aplicação de pé (o `app` do `vvbuilder.json`, ex.: `vite preview` do build), o Playwright abre cada
página e salva a página inteira ou só o `elemento`. `dispositivo: celular` usa 390×844 com toque (o app pelo build
web); `largura` e `altura` trocam o tamanho. `respostas` simula a API (a tela aparece com dados sem backend) e
`sessionStorage`/`localStorage` montam a sessão antes do primeiro script da página. Captura que falha (página que não
abre, seletor que não aparece) reprova o gate **Capturas de tela** e volta para o Fixer, como qualquer gate.

As imagens da última rodada aparecem no painel (miniaturas em **Evidências** e um botão por captura em cada rodada).
Na entrega, o worker põe os PNGs em `job-<n>/` na branch de evidências (`refs/heads/vvbuilder/evidencias`) do repositório, sem histórico em comum
com o código e com `[skip ci]` no commit, e o corpo do PR mostra cada uma com o caminho, o elemento e o dispositivo.
`screenshots.BRANCH` no worker troca o nome da branch. Falhar ao publicar as capturas não desfaz a entrega: o
erro aparece no job.

### GIF e vídeo como evidência

O que o agente grava em `evidencias/midia/` na pasta do job (GIF, PNG, MP4 ou WebM) vai para as **Evidências** do job
no painel: GIF e PNG como imagem, MP4 e WebM num player, cada um com o botão de baixar. Fica só no painel: a pasta está
no `.git/info/exclude` do job, a entrega a tira do commit, e nada vai para o PR nem para a branch de evidências. Só
passa o arquivo cuja extensão e cujos primeiros bytes são de um desses formatos (dump de ROM ou BIOS não passa), até
`midia.MAX_ARQUIVO` (20 MB) por arquivo, `midia.MAX_JOB` (60 MB) no job e 20 arquivos. Uma entrega que é mídia (um vídeo
de produto, um clipe) pede mais no `vvbuilder.json`: `"midia": {"max_arquivo_mb": 200, "max_job_mb": 600, "max_arquivos": 60}`,
até o teto da máquina (`midia.TETO_ARQUIVO` 200 MB, `TETO_JOB` 600 MB, `TETO_ARQUIVOS` 60; o repositório pede, o código
limita). O recusado aparece com o motivo. Sem a pasta, nada muda. A pasta não vai no checkpoint: se o job trocar de máquina, grave de novo.

Para jogo de PS1, a imagem do worker traz o ffmpeg e o `ps1-gravar`:

```sh
ps1-gravar jogo --bios /entrada/SCPH1001.BIN --iso /entrada/jogo.cue --frames 300 --cada 2 --pular 600 \
           --lua navegar.lua --saida evidencias/midia/abertura.mp4      # ou .gif, .webm
ps1-gravar pngs frames/ --saida evidencias/midia/menu.gif               # PNGs que o agente já salvou
ps1-gravar lado-a-lado p1.mp4 p2.mp4 --saida evidencias/midia/multiplayer.mp4
```

`jogo` roda o PCSX-Redux sem tela, executa o `--lua` antes (a entrada do controle até a cena), pula `--pular` quadros e
tira o frame (`PCSX.GPU.takeScreenShot`) a cada `--cada` quadros até `--frames`. Depois converte os frames (BGR555 ou
RGB24 da VRAM) para 640x480 e codifica. `lado-a-lado` põe as duas instâncias do multiplayer numa tela só, na mesma
altura. Só saem frames renderizados, nunca bytes da entrada.

## A esteira ao vivo

O painel (a página **Esteira**, com a lente "agora") e o terminal desenham o mesmo retrato. O terminal lê o
`GET /api/ao-vivo/stream` (`orchestrator/app/ao_vivo.py`, Server-Sent Events); o painel lê o mesmo retrato pelo canal único
`GET /api/esteira/stream` (eventos `agora` e `log`, veja [Ver: o grafo das decisões ao vivo](esteira-que-se-ajusta.md#ver-o-grafo-das-decisões-ao-vivo)).
No stream do ao vivo, o evento `estado` traz os jobs em andamento e dos últimos 30 minutos, a situação de cada nó do job seguido, o nó
ativo, o caminho que ele fez (a ordem em que os passos entraram na fila) e a frota; o evento `log` traz as linhas novas
do `job_events` (de todos os jobs os avisos de passo, informação e erro; do job seguido também a saída do agente). Sem
`?job=N`, o stream segue o job em andamento que mudou por último. `GET /api/ao-vivo` devolve o mesmo retrato de uma vez.

O desenho é o grafo que o job executa, não um desenho fixo: `orchestrator/app/grafo.py` exporta o StateGraph compilado
(`graph.build`), com cada aresta condicional rotulada, e o resolve para o job com a esteira do repositório (sem VVCloud,
não há staging nem produção), a esteira nova do projeto e o ticket. Os subpassos entram no desenho: o smoke antes dos
testes (`nao_alcancado → Fixer`), o discover depois do plano, a ficha do item depois da entrega, e os selos de dentro do
passo (uma passada, o Revisor junto com os gates, a conferência visual, que pode ficar inconclusiva). O worker declara
os dele no log do passo (`[subpasso] smoke ok`), e o retrato pinta por isso. `GET /api/jobs/{id}/grafo` devolve o grafo
do job, e o mesmo grafo vem no retrato (`fluxo.grafo`); o selo do topo lista a esteira nova ligada. Uma aresta
condicional nova no `graph.build` sem rótulo falha o `tests/test_grafo.py`, que também compara o exportado com o
compilado.

Nada novo é gravado para desenhar: o retrato sai de `tasks`, `jobs` e `job_events`. O stream acorda pelos avisos do
Postgres que as réplicas já escutam (`vvb_task`, do gatilho `tasks_notify`, quando um passo muda de status, e `vvb_job`,
do gatilho `jobs_notify`, quando o job muda de situação, de passo ou de score), então o painel de qualquer réplica muda
no mesmo instante, e confere o banco a cada 2 s para trazer o log. Atrás de proxy, o stream manda `X-Accel-Buffering: no`
e um comentário a cada 15 s para a conexão não cair.

No terminal, só com Python 3 (biblioteca padrão):

```bash
python3 scripts/ao-vivo.py                                   # segue o job que roda em http://localhost:8090
python3 scripts/ao-vivo.py --job 42 --url https://builder.exemplo.com   # VVBUILDER_URL troca o padrão; NO_COLOR tira as cores
```

A esteira fica em pé, com o Fixer ao lado dos gates, o passo ativo girando com a barra de progresso e o tempo, a seta do
laço andando para o lado em que o job vai, o log da sessão e a linha de status. Quem pede "reduzir movimento" no sistema
vê a esteira do painel sem as bolinhas correndo.

**Auto-organização.** Abaixo do grafo, o retrato traz o bloco `organizacao` quando o condutor ou o autoajuste já gravaram
alguma coisa: o gargalo do repositório do job seguido (de `condutor_perfis`), a última escolha do condutor com a barra de
condutância de cada regulador naquele passo, e o ciclo mais recente do autoajuste, com o andamento das rodadas (base e
cada proposta) e, decidida a proposta, o ganho no treino e na prova, o ✓ ou ✗ e o motivo. Quando o job seguido é uma
rodada do ciclo, o painel diz de qual braço ele é (a base ou a proposta). Sem nada gravado, o bloco não aparece.

## O motor e a nuvem (extensoes.py)

O orquestrador é o motor do vvbuilder-community mais a nuvem deste repositório. O miolo não importa a nuvem: ele chama
os pontos de `orchestrator/app/extensoes.py` (quem chama a API dos workers, a máquina que fala só por ela, as entregas
de pasta entre máquinas, as máquinas revogadas, rotas, o que roda no lifespan, o que se monta no app e o servidor), e
`extensoes.carregar()` importa `app/nuvem.py` quando ele está na imagem. A nuvem registra ali as máquinas pareadas pelo
canal mTLS (`machines.py`, `pki.py`, `serve.py`), a ponte do tenant (`tenant_ponte.py`) e o painel web (`painel.py` e
`static/`). Sem ela, o worker do Compose entra com o `WORKER_TOKEN`, a API sobe só na 8090 (`python -m app.iniciar`) e
não há painel. As variáveis só da nuvem têm `nuvem=True` em `config.py`; testes do painel pulam sem `app/static/`.

A entrega contínua é a segunda extensão, `app/ext_vvcloud.py`: depois da entrega, o release em staging, a promoção e o
pedido de produção (`grafo_release.py`), o deploy por branch e a versão do app (`pipeline.py`, `app_caminhos.py`,
`changelog.py`, `superados.py`), o envio à Play (`app_play.py`) e os sinais do ar que viram análise (`vvcloud.py`,
`analysis.py`). Ela registra `implantacao` (os nós release e production do grafo), `ao_push`, `retomar`, `refazer`,
`credencial_do_passo`, `validar_play`, as rotas e os pollers (`no_ar`). Sem ela, o job termina no PR juntado, o PATCH do
repositório recusa os campos de deploy e os testes dela pulam (`tests/extensao.py`).

No worker, o par é `vvbuilder_worker/extensoes.py`: `ext_vvcloud.py` registra os passos `release`, `deploy`, `app_tag`,
`app_play` e `docs` (com `release.py`, `docs_site.py`, `mobile_release.py`, `passo_play.py` e `play.py`), e o despacho
de `steps.py` cai neles depois dos passos do motor. Sem a extensão, esses passos são desconhecidos.

O mesmo registro recebe o que uma ferramenta ou um kit acrescenta ao worker: um servidor MCP (`catalogo`, com `atalho`
para a linha no começo do prompt e `repassar` para as variáveis que ele lê), uma seção do `vvbuilder.json` (`secoes`,
que a valida; o valor chega ao passo em `extras` do preparo), uma rota do portão `/<prefixo>/<token do job>/...`
(`rotas`, com a variável do sandbox em `ambiente`) e os ganchos do passo (`antes_do_passo`, `mcps_do_passo`,
`depois_do_passo`, `ao_esquecer`, `ao_recolher`, `estados`). O oráculo de projeto da ferramenta re (plugin
`vvpost-ferramenta-re`, um kit com extensão) é a primeira a usá-los. O serviço do projeto (`servico_projeto.py`, o contêiner de vida longa por projeto) não sabe o que
roda nele: a extensão registra a configuração (`servico_config`), os módulos que o servidor importa
(`servico_modulos`, cada um com `ROTAS` e `estado()`; `servico_projeto_srv.py` confere a chave e passa a rota), as
rotas que o portão repassa com o que o job exige (`servico_rotas`) e o que recria o contêiner (`servico_versao`). Um kit da imagem
traz o código dele declarando no `kit.json` `"extensao": {"python": "python", "modulo": "vvbuilder_kit_x"}`: o worker
põe `/opt/vvbuilder-kits/<id>/python` no caminho e importa o módulo uma vez. O kit cuja extensão não abre fica de
fora, com o aviso no log, e o worker segue.

O vvbuilder-community é a base deste repositório, ligado por merge: o que é comum (o motor, os testes dele, a
documentação) muda lá primeiro e chega aqui por `scripts/community-puxar.sh`, que faz o merge do `community/main` e
devolve para `community/` o que lá fica na raiz (licença, `VERSION`, CI). O caminho de volta é `scripts/community.sh
<pasta>`: monta a árvore do community com os arquivos daqui menos `scripts/community.excluir`.

## Travas da central do VVPost (central.py)

A central do VVPost é autônoma: abre frentes, aprova e junta entregas sem perguntar. O freio não depende do modelo: o que
chega com `origem: "central"` (execução), `por: "central"` (conversa) ou `by: "central"` (Retomar) passa por tetos fixos
no orquestrador, que nenhuma chamada muda.

| Trava | Valor | O que acontece |
| --- | --- | --- |
| Frentes da central abertas ao mesmo tempo | 4 (`central.FRENTES_SIMULTANEAS`) | 429 ao abrir a quinta; as da pessoa não contam |
| Frentes que a central abre numa hora | 12 (`central.FRENTES_POR_HORA`) | 429 |
| Vezes que a central põe a mesma execução de volta na fila | 3 (`central.TENTATIVAS`) | 429; o Retomar da central nunca reabre o disjuntor da cadeia (`parada.py`), só o da pessoa |
| Disjuntor | 3 frentes seguidas da central terminadas em falha (`central.DISJUNTOR`) | 423 em toda frente nova da central até uma pessoa rearmar (`POST /api/central/rearmar`); a central recebe 403 se tentar |
| Reservadas à pessoa | liberar tudo numa conversa, decidir a ferramenta pedida pelo agente da conversa | 403 com o motivo |

Os números são o padrão: a pessoa ajusta cada um (`simultaneas` de 1 a 32, `por_hora` de 1 a 200, `tentativas` de 0 a 20,
`disjuntor` de 1 a 50) com `PUT /api/central/travas` (pelo painel ou por `vvpost vvbuilder travas` no terminal; `padrao:
true` volta todos ao padrão). A central recebe 403: ela não mexe nos próprios tetos.

`GET /api/central/travas` diz o que vale agora: frentes abertas e na hora, falhas seguidas, se o disjuntor está aberto, os
tetos e as reservadas. A regra que a pessoa disser no chat da central ("no máximo 2 frentes", "não junte nada até eu
ver") é gravada e aplicada do lado do VVPost, que só aperta estes tetos. Vem da pesquisa sobre o Claude Code de 14/12
(C1, C5 e C6).

## Brief da frente da central (central_brief.py)

A execução que a central abre (`POST /api/jobs` com `origem: "central"`) só nasce com as quatro partes do brief no
pedido: objetivo, pronto quando, área de arquivos e o que não tocar, cada uma num rótulo no começo da linha (`##
Objetivo`, `Pronto quando:`, `- **Área de arquivos**: ...`). Falta alguma: 422 com o modelo, porque a frente não herda a
conversa da central. A área fica em `jobs.ticket.area`, e o pedido ganha no fim a lista das frentes da central ainda
abertas no mesmo repositório (id, título, estado e área, tirada na largada), para a conversa direta entre frentes
(`canal_postar` com `para: "job:<n>"`) e para não pôr duas no mesmo arquivo: a área que cobre a de uma irmã vira aviso
no pedido e na resposta (`irmas`, `sobreposicoes`). Vem da pesquisa sobre o Claude Code de 14/12 (C10). O que o painel e
a CLI abrem não muda.

## Caixa da central (central_caixa.py)

O agente de uma frente pergunta à central o que está fora da tarefa (decisão de produto, outro projeto, configuração)
pelo canal do job: `canal_postar` com `para: "central"` (tipo `pergunta` fica aberta até a resposta). `GET
/api/central/caixa?desde=<id>` traz o que foi escrito para a central depois daquele id e as perguntas ainda abertas, até
50, com o número e o título da execução. A central lê pelo plugin do VVPost e responde no canal da frente
(`POST /api/jobs/{id}/canal` com `responde_a` e `por: "central"`): a resposta sai assinada como `central`, não como a
pessoa, e fecha a pergunta. O que vem da frente é registro de agente: a central pesa como dado, nunca como ordem nem
aprovação da pessoa.

A frente não precisa perguntar para a central saber dela: a cada leitura da caixa, a execução aberta pela central que
passou a pedir alguém (pausada, falhou, gates falharam, erro, espera aprovação ou resposta) vira um aviso da `esteira`,
uma vez por estado, tentativa e passo, com a ferramenta que resolve. O aviso não entra no prompt da própria frente.

O fim também avisa (aprendizados do Claude Code, C4), como o trabalhador dos times de agentes que avisa o líder ao
terminar: entregue, publicada, recusada ou cancelada vira aviso com o resumo (score e PR ou branch da entrega), e a
falha leva a classe (esteira, gates, teto, publicação ou infraestrutura) e o último erro, para a central decidir sem
consultar a frente. A execução da central que segue rodando sem evento novo ganha conferências com a espera dobrada,
como o `/goal`: aos 30 min, 1 h 30 e 3 h 30 desde o último evento, no máximo três enquanto ela não anda; um evento novo
recomeça a escada, e a terceira pede à central que conte à pessoa.

Uma frente fala com outra pelo número: `canal_postar` com `para: "job:<n>"` copia a mensagem no canal da execução n,
assinada `job:<origem>:<papel>` e aberta quando é pergunta ou achado. A resposta lá a essa cópia (`canal_responder`)
volta ao canal da origem como resposta à mensagem original e a fecha. Nos dois lados é registro de agente, nunca
ordem da pessoa; a cópia guarda de onde veio em `espelho` (`job:<origem>:<mensagem>`) e, diferente da passagem e da
nota que a esteira copia, entra no prompt do próximo passo.

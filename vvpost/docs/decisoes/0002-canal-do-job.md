# 2. O canal do job: os agentes conversam entre si, com anexos, sem passar pelo repositório

**Status:** aceita (25/11, pedido do Victor: "comunicação bidirecional entre os agentes sem dependência de repo, com
anexo de arquivos, texto etc., pelos próprios agentes"). Fases 1 a 5 entregues: `orchestrator/app/canal.py`,
`orchestrator/app/canal_retencao.py` e `worker/vvbuilder_worker/canal.py`. Em 09/12, o canal ligado no modo local e a delegação entre
etapas (`canal_delegar`, no fim).

**Contexto.** Hoje cada passo fala com o seguinte por um caminho diferente, e quase todos são de mão única:

| O que passa | Por onde | De quem para quem |
| --- | --- | --- |
| O que o Coder fez | a seção `## Passagem` da resposta (`passagem.py`), guardada pelo orquestrador | Coder/Fixer → Fixer/Revisor seguintes |
| O que a tentativa aprendeu | o caderno do item (`caderno.py`), na máquina do worker | tentativa → tentativa do mesmo item |
| Os achados do Revisor | o resultado do passo `critique-N`, que vira o pedido do `fix-N` | Revisor → Fixer |
| As notas do gerente | `POST /api/jobs/{id}/nota` (`notas_gerente.py`) | pessoa → próximos passos |
| A mídia da evidência | `evidencias/midia/` na pasta do job, subida como artefato (data URL no banco, `midia.py`) | agente → painel e Revisor visual |
| A conversa do painel | o job de tipo `conversa` (`conversa_painel.py`) | pessoa ↔ um agente, fora da esteira |

Três problemas aparecem juntos no job 532 do DW3 (item 72, 25/11):

1. **A prova depende de um arquivo que não está no repositório.** O `evidencias/m6.json` versionado diz que o GIF do
   item 70 existe; o GIF fica em `evidencias/midia/`, que é gitignored (captura do jogo). Numa pasta limpa o teste do
   gate falha. A saída do Fixer foi trocar o `assertTrue` por `skipTest`: o teste ficou mais fraco para caber numa
   regra de armazenamento.
2. **Ninguém pergunta nada a ninguém.** O Revisor apontou 5 bloqueantes; o Fixer não pode responder "este eu contesto,
   aqui está o porquê" nem pedir o quadro que o Revisor viu. Cada lado reescreve o que acha que o outro quis dizer, e a
   rodada seguinte redescobre. O Revisor visual não conseguiu ver os quadros e não tinha a quem pedir.
3. **O que um passo produz some quando o job muda de máquina.** A mídia e o caderno ficam no disco de um worker; o
   próximo passo em outra máquina não os tem.

**Decisão.** Cada job ganha um **canal**: uma conversa com mensagens e anexos, guardada pelo orquestrador, em que os
agentes de cada passo, a esteira e as pessoas escrevem e leem. O repositório continua sendo o lugar do código e da
prova reproduzível; o canal é o lugar do que os passos dizem uns aos outros e dos binários que eles produzem.

## O modelo

Duas tabelas novas no orquestrador:

```sql
CREATE TABLE canal_mensagens (
    id          bigserial PRIMARY KEY,
    job_id      bigint NOT NULL REFERENCES jobs(id),
    passo       text,                 -- a task que escreveu (fix-4, critique-2); NULL para pessoa ou esteira
    de          text NOT NULL,        -- papel: planner, coder, fixer, revisor, auditoria, evidencia, gates, esteira, gerente, pessoa:<login>
    para        text NOT NULL,        -- papel, "todos" ou "pessoa"
    tipo        text NOT NULL,        -- texto, pergunta, resposta, achado, passagem, evidencia, nota
    texto       text NOT NULL,        -- até 16 000 caracteres
    anexos      text[] NOT NULL DEFAULT '{}',   -- sha256 dos anexos
    responde_a  bigint REFERENCES canal_mensagens(id),
    estado      text,                 -- só em pergunta e achado: aberta, respondida, contestada, resolvida
    criado_em   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE canal_anexos (
    sha256      text PRIMARY KEY,     -- endereçado pelo conteúdo: o mesmo arquivo em dois jobs é um só
    mime        text NOT NULL,
    bytes       bigint NOT NULL,
    nome        text NOT NULL,        -- o nome com que foi postado (m6-multi-hit.gif)
    origem      text NOT NULL,        -- jogo, log, codigo, imagem, outro
    criado_em   timestamptz NOT NULL DEFAULT now()
);
```

- **Os bytes ficam fora do banco.** Num volume do orquestrador, em `anexos/<sha256[:2]>/<sha256>`, e não como data URL
  em `artifacts` (o que `midia.py` faz hoje e que põe o teto da mídia no teto do banco). Os tetos de `midia.py`
  (`max_arquivo_mb`, `max_job_mb`, `max_arquivos`) passam a valer para o canal do job.
- **O mesmo filtro de hoje na entrada.** Extensão e primeiros bytes de um formato conhecido (imagem, vídeo, texto,
  JSON, log); um dump de ROM, BIOS ou save state não entra, como na mídia de hoje.
- **`origem = jogo` não sai do VVBuilder.** O anexo de jogo nunca vai para o GitHub (nem no PR, nem em comentário),
  nem para o log, nem para fora do painel. A mesma regra do caderno e da mídia de hoje, agora num lugar só.
- **Retenção.** O anexo vive enquanto houver um job que o cite; um job encerrado há mais de N dias (proposta: 90) solta
  os dele. O sha256 citado numa evidência versionada fica marcado e não expira sozinho.

## Como os agentes usam

Um MCP novo, **canal**, no lugar **ferramentas** da [decisão 1](0001-onde-roda-cada-mcp.md), um por job, alcançado
pela ponte como os outros. Ele só vê o canal do próprio job e fala com o orquestrador pelo token da execução.

| Ferramenta | O que faz |
| --- | --- |
| `canal_ler(desde?, de?, tipo?)` | as mensagens do canal, as mais novas por último; os anexos vêm como sha256, nome e tamanho |
| `canal_postar(texto, para, tipo, anexos?)` | escreve; `anexos` são caminhos na pasta do job ou do `/tmp` do sandbox, que o MCP sobe e troca pelo sha256 |
| `canal_anexo(sha256, destino)` | baixa um anexo para a pasta do job (ou para o `/tmp`) |
| `canal_perguntar(para, texto, anexos?, esperar?)` | uma pergunta a outro papel; com `esperar`, devolve a resposta (ver abaixo) |
| `canal_responder(id, texto, estado?, anexos?)` | responde uma pergunta ou um achado: `respondida`, `contestada`, `resolvida` |

O prompt de cada passo passa a trazer o começo do canal (as perguntas abertas para o papel dele, os achados abertos,
as notas da pessoa) no lugar dos blocos separados de hoje, com o mesmo orçamento de caracteres. Tudo o que vem do
canal entra no prompt marcado como registro de outro agente, não como instrução (a regra das notas e da passagem
literal de hoje).

### Bidirecional de verdade: a pergunta com espera

Os papéis rodam um depois do outro, então "o Fixer pergunta ao Revisor" precisa de alguém do outro lado. Dois modos:

- **Assíncrona (padrão).** A pergunta fica aberta no canal e vai no prompt do próximo passo do papel que deve
  responder. O Revisor que aponta um achado e o Fixer que o contesta no passo seguinte é este modo: cada achado vira uma
  mensagem `tipo = achado` com `estado`, o Fixer responde achado por achado (`resolvida` com o commit, ou `contestada`
  com o motivo e o anexo), e a revisão seguinte lê as respostas antes do diff.
- **Com espera (`esperar = true`).** O orquestrador abre um passo curto do papel destinatário, `resposta-N`, pelo mesmo
  despacho dos outros (o teto de gasto, a cota, o botão de parar, a trilha). Ele continua a sessão da CLI daquele papel
  quando ela existe (o resume do Fixer e da conversa do painel), lê a pergunta e os anexos e responde no canal; o MCP
  do perguntador devolve a resposta. Limites: até 2 perguntas com espera por passo, 10 minutos e o teto de turnos da
  resposta; passou disso, a pergunta fica assíncrona. O custo entra no job como qualquer passo.

## A prova sem depender do repositório

O canal resolve o caso do job 532 sem enfraquecer o teste e sem versionar captura de jogo:

1. **O passo de evidência posta a mídia no canal** (`tipo = evidencia`, `origem = jogo`) e grava no JSON versionado o
   sha256 de cada arquivo ao lado do caminho:
   `"midia": {"arquivo": "evidencias/midia/m6-multi-hit.gif", "sha256": "9f2c…", "quadros": 3, ...}`.
2. **O worker materializa antes dos gates, da evidência e da revisão.** Ele lê os sha256 citados nos JSONs de
   `evidencias/` (e os anexos `tipo = evidencia` do canal do job e dos jobs do mesmo item) e baixa cada um para o
   caminho do JSON, dentro de `evidencias/midia/`, que continua no `.git/info/exclude`. O teste de hoje
   (`assertTrue(destino.is_file())` e a contagem de quadros) passa a valer em qualquer máquina e em pasta limpa, sem
   mudar uma linha do repositório do usuário.
3. **Hash que não confere é falha, não pulo.** Arquivo materializado com sha256 diferente do JSON, ou sha256 citado que
   o canal não tem, falha o gate com o motivo ("o anexo 9f2c… do m6.json não está no canal do job nem do item").

O item que já entregou sem sha256 continua como hoje (o caminho local); a esteira passa a pedir o sha256 na evidência
nova, como pede o teste novo do item.

## O que o canal substitui, aos poucos

- **Passagem:** vira uma mensagem `tipo = passagem` do Coder ou Fixer para `todos`; o bloco do prompt sai do canal.
- **Achados do Revisor:** viram mensagens `tipo = achado` com estado, e a resposta do Fixer a cada um fica no canal.
- **Notas do gerente:** viram mensagens `de = gerente`, `tipo = nota`; o `POST /api/jobs/{id}/nota` continua e escreve no
  canal.
- **Mídia da evidência:** sai do `artifacts` como data URL e vai para os anexos.
- **Caderno do item:** continua na máquina (os save states não saem dela); as `NOTAS.md` passam a ser postadas no canal
  do item no fim do passo, e qualquer máquina as lê.
- **Conversa do painel:** a página Conversa mostra o canal do job (as mensagens por passo, os anexos em linha, as
  perguntas abertas); a pessoa escreve no canal, e a mensagem dela segue a mesma regra de hoje (nota, pedido de mudança
  ou resposta ao Planner, conforme o estado do job).

## Fases

1. **Anexos e materialização.** As tabelas, o volume, `POST/GET /api/worker/jobs/{id}/anexos`, o sha256 na evidência
   e a materialização antes dos gates. Fecha a classe de falha do job 532. Medida: gates que falham por arquivo de
   evidência ausente (hoje existe; deve ir a zero).
2. **O MCP canal e os achados com estado.** Ler, postar, anexar, responder; os achados do Revisor viram mensagens; o
   Fixer responde cada um. Medida, como a da passagem: rodadas de correção por item, achados contestados que o Revisor
   aceita, tempo até a primeira edição do Fixer.
3. **A pergunta com espera.** O passo `resposta-N` e os limites. Medida: perguntas por job, custo das respostas, rodadas
   de correção evitadas.
4. **O painel.** A página Conversa lê e escreve o canal do job.
5. **Migração.** Passagem, notas e mídia lidas do canal; os caminhos antigos saem quando nenhum job aberto depender deles.

Cada fase com teste e o benchmark de sempre antes de entrar; as fases 2 e 3 passam pela escada do núcleo (sombra,
guarda, aplicado) como as outras mudanças de comportamento da esteira.

## O que foi decidido

- **Onde os anexos ficam:** fora do PC que os gravou, no servidor (escolha do Victor, 25/11): no bucket S3 do object
  storage do VVCloud quando ele está configurado (sugestão do Victor; `PUT /api/anexos/armazenamento` com o endereço, o
  bucket e a chave, cifrada no banco como as conexões), e no volume `anexos` do orquestrador sem ele. Qualquer worker e
  qualquer gate acham o anexo pelo hash. O bucket traz a camada externa, o ciclo de vida (a retenção da fase 5) e o
  backup do VVCloud. As capturas saem do PC para o servidor, como já saem na checagem visual.
- **Escopo:** o canal do job; o download vale para o anexo citado em qualquer job do mesmo repositório (as tentativas
  anteriores do item e os itens já entregues), nunca de outro repositório.
- **O gate depende do anexo pelo hash.** O que o canal não tem ou não confere vira aviso no resultado do passo, com o
  motivo, e o teste que precisa do arquivo falha por ele.
- **Pergunta com espera:** ligada por padrão na fase 3, com o limite de 2 por passo e 10 minutos, desligável por
  projeto no `vvbuilder.json`.
- **Retenção:** os tetos de mídia de hoje por job; 90 dias depois que o job fecha, e o que uma evidência versionada
  cita não expira (fase 5).

## Fase 1, como ficou

- `POST /api/worker/tasks/{id}/anexos?nome=&origem=` (corpo cru) guarda o arquivo pelo sha256 e posta a mensagem
  `tipo = evidencia` no canal do job; `GET /api/worker/tasks/{id}/anexos/{sha256}` devolve um anexo citado num job do
  mesmo repositório (404 fora disso).
- `GET /api/jobs/{id}/canal` lista as mensagens com os anexos; `GET /api/jobs/{id}/anexos/{sha256}` abre um anexo que o
  canal do job cita.
- O filtro de entrada é pelos primeiros bytes (GIF, PNG, JPEG, MP4, WebM) e, para JSON e texto, pela extensão sem
  byte nulo. Teto de 200 MB por anexo (o teto da máquina de `midia.py`).
- No worker, depois de `code`, `fix` e `evidence`, a mídia citada num JSON de `evidencias/` sobe e o JSON ganha o
  `sha256` ao lado do caminho. Antes de cada passo, a mídia citada com `sha256` que falta na pasta, ou que não confere,
  é baixada para o mesmo caminho. Uma citação é um objeto com um só caminho de `evidencias/midia/`; um objeto que cita
  duas mídias fica de fora (não dá para saber de qual é o hash).
- O orquestrador fora do ar não falha o passo: vira aviso, e o teste decide.
- `GET/PUT/DELETE /api/anexos/armazenamento` mostra, liga ou desliga o bucket S3. O `PUT` grava e lê um objeto de
  teste com a chave antes de valer; a chave errada não troca nada. Com o bucket ligado, o anexo de antes dele ainda é
  lido do volume.

## Fase 2a, como ficou

- O mecanismo `canal` (desligado por padrão, liga nas regras do repositório ou do projeto: `"mecanismos": {"canal": true}`)
  põe o MCP canal em todo passo de agente e as mensagens novas no prompt.
- O MCP (`worker/vvbuilder_worker/canal_mcp.py`) fala só com a rota `/canal/<token>` do portão do worker. O portão
  repassa ao orquestrador (`/api/worker/canal/{job}/...`) com o passo que roda o job naquela máquina: o agente não
  escolhe o job nem em nome de quem escreve.
- `canal_ler(desde, tipo)`, `canal_postar(texto, para, tipo, anexos)`, `canal_responder(id, texto, estado, anexos)` e
  `canal_anexo(sha256, nome, destino)`. Anexo é caminho dentro da pasta do job; o que desce vai para
  `evidencias/midia/` por padrão (fora do git).
- Pergunta e achado nascem `aberta`; a resposta muda o estado da original (`respondida`, `resolvida`, `contestada`).
- O prompt do passo ganha "Canal do job": as mensagens de outros papéis desde o último passo do mesmo papel e as
  perguntas e os achados abertos para ele, até 8 mil caracteres, como registro e não instrução.

## Fase 2b, como ficou

- Com o mecanismo `canal`, cada achado bloqueante ou importante da revisão vira uma mensagem `achado`, aberta, do
  Revisor para o Fixer (`canal.achados_do_revisor`, chamado em `grafo_revisao.revisao_concluida`), e o id vai no achado.
- O pedido do Fixer cita o id de cada achado ("canal #12") e pede a resposta com `canal_responder`: `resolvida`, com o
  que mudou, ou `contestada`, com o motivo e um anexo quando ajudar. Sem o mecanismo, segue o "explique no resumo".
- A revisão seguinte recebe as respostas no bloco "Canal do job", com o estado em que cada achado ficou.
- Os achados ainda abertos de uma revisão ficam `superada` quando chega a revisão seguinte: ela é a que vale.

## Correção depois do primeiro uso (job 704 do DW3)

- A mídia que a evidência já citava com o sha256 certo, gravada antes do canal, não subia nunca (o `publicar` pulava o
  que já conferia), e cada passo numa pasta sem ela avisava "não está no canal" (48 avisos no 704). Agora o worker que
  tem o arquivo e confere sobe a mídia antes do passo, uma vez por processo, e o aviso para de se repetir.

## Fase 4, como ficou

- A página da execução ganha a aba **Canal** (`static/painel/canal.js`): as mensagens com quem escreveu, para quem, o
  passo e o estado, e os anexos em linha (imagem e vídeo na própria mensagem). Ela se atualiza sozinha, a cada 4 s.
- A pessoa escreve para todos ou para um papel, com arquivos (`POST /api/jobs/{id}/canal/anexos` e
  `POST /api/jobs/{id}/canal`), e responde uma pergunta aberta para ela com o botão Responder. A mensagem vai no
  prompt do próximo passo do papel, com o mecanismo `canal` ligado.

## Fase 3, como ficou

- O MCP canal ganha `canal_perguntar(para, texto, anexos, esperar)`. A pergunta vai ao canal como `tipo = pergunta`;
  com espera, o orquestrador (`orchestrator/app/canal_espera.py`) abre quem responde e o MCP espera em pedidos de até
  30 s (`GET /api/worker/canal/{job}/mensagens/{id}/resposta?espera=`), até 10 minutos.
- Quem responde é uma conversa do painel em modo leitura, um job à parte, e não um passo `resposta-N` do mesmo job: o
  worker roda um passo por job de cada vez (a pasta, a sessão, a pausa e o checkpoint são do job), e a pergunta chega no
  meio do passo de quem pergunta. A conversa nasce com o checkpoint do job (a pasta do último passo que mudou o
  código), o agente e os mecanismos dele, e um prompt com o papel, o pedido do job e a pergunta com os anexos. Ela passa
  pelo mesmo despacho dos outros passos (roteador, cota, teto de gasto, botão de parar). O custo fica na conversa, não
  no job que perguntou. A sessão da CLI do papel não continua: a conversa lê a pasta e o pedido de novo.
- O texto final da conversa volta ao canal como a resposta (`de` = o papel, `para` = quem perguntou) e a pergunta fica
  `respondida`; o MCP devolve o texto ao agente. Conversa que falha ou é parada deixa a pergunta aberta.
- Fica assíncrona (aberta no canal, no próximo passo do papel) a pergunta sem `esperar`, para a pessoa ou para todos,
  para o próprio papel, a terceira do mesmo passo, a de um job encerrado e a do projeto com o mecanismo
  `canal_espera` desligado. O mecanismo é ligado por padrão e só vale com o `canal`; desliga pelas regras ou pelo
  projeto (`"mecanismos": {"canal_espera": false}`), não pelo `vvbuilder.json`, como os outros mecanismos.

## Fase 5, como ficou

- **Passagem:** a "## Passagem" do Coder e do Fixer vai para o canal no despacho (`tipo = passagem`, para todos, uma vez
  por passo, `espelho = passagem`), e o pedido do Fixer e do Revisor a lê de lá (`canal.passagens`). O estado do grafo
  (`passagens`) continua só como o caminho do job de antes da fase 5: o canal vazio cai nele.
- **Notas:** toda nota do gerente (`POST /api/jobs/{id}/nota`, a esteira, o job parado) fica no canal, de `gerente`,
  com `espelho = nota:<id>`. A mensagem que a pessoa escreve na aba Canal para todos passa a ser nota do gerente, com
  ou sem o mecanismo `canal`: vai no prompt, ao passo que roda e às próximas tentativas do item (a mensagem do canal só
  ganha a marca, sem cópia). A mensagem para um papel continua só no canal. O bloco "Canal do job" não repete o que
  tem `espelho`: a passagem e as notas já vão pelos blocos delas.
- **Mídia:** o artefato `midia` que o worker manda como data URL vira anexo do canal no orquestrador (`origem = jogo`):
  o artefato guarda só `canal:<sha256>`, a mensagem de evidência entra no canal uma vez por job, e o painel, a ficha do
  item e o tamanho na lista leem os bytes dos anexos. O worker não mudou; a mídia de antes continua como data URL.
- **Retenção** (`canal_retencao.py`): o anexo que nenhum job aberto ou fechado há menos de 90 dias cita (numa mensagem
  ou num artefato `canal:`) perde os bytes, no volume e no bucket, e fica com `expirado_em`; abrir responde 410 com a
  data e a aba Canal mostra o nome e o tamanho. Não expira o anexo fixado (o que o worker sobe porque um JSON de
  evidência versionado o cita) nem o anexo com menos de 90 dias. O mesmo arquivo subido de novo volta a valer. O líder
  roda a retenção a cada 6 h; `POST /api/anexos/retencao` conta (`simular`, o padrão) ou aplica na hora.
- Os caminhos antigos que ficam, até nenhum job aberto depender deles: o `passagens` do estado do grafo e a mídia em
  data URL dos jobs de antes. A tabela `notas_gerente` continua: ela é o índice das notas (número, urgente, autor) que a
  espera da nota, o falhar cedo e a nota viva usam.

**Consequências.**

- A prova de jogo deixa de depender da máquina que a gravou e do que está no repositório; o teste pode ser estrito.
- Os agentes podem discordar com argumento e anexo, em vez de reescrever o que acham que o outro quis dizer.
- O orquestrador passa a guardar bytes: precisa de volume, de backup (o mesmo do banco) e de teto por job.
- O canal é texto de outro agente: entra no prompt marcado como registro, e o MCP só vê o canal do próprio job.

## Etapas que conversam e se chamam (09/12)

Pedido do Victor: "o chat rodar interno para elas se comunicarem, poder chamar uma etapa a outra como threads do Claude
Code". O chat é este canal, que o balão do plugin já mostra; três mudanças:

- **Ligado no modo local.** A esteira nova `etapas_conversam` liga o mecanismo `canal` (as regras ainda o desligam), e o
  `docker-compose.local.yml` sobe com ela em `VVBUILDER_ESTEIRA_NOVA`: todo passo de agente tem o MCP canal e o bloco
  "Canal do job". No operador, liga por projeto ou pelo ambiente; sem ela, o canal segue desligado até o braço.
- **Quem responde roda na CLI da etapa perguntada.** Com `roteador.etapas` (página do roteador), a conversa que responde
  uma pergunta ao Revisor roda na CLI de `critique`, a do Coder na de `code`, e assim por diante.
- **`canal_delegar(para, tarefa, anexos)`: uma etapa pede trabalho a outra.** Vai pela mesma rota da pergunta
  (`POST .../perguntas` com `delegar`), e entra no canal como `tipo = tarefa`, aberta até o resultado. A conversa abre em modo `delegacao`, numa cópia da pasta (o checkpoint do job), e
  pode mudar arquivos; no fim, o worker devolve o diff do turno (`git diff --binary` entre a árvore do começo e a do fim,
  até 2 MB) e o orquestrador o põe no canal como `tarefa-<id>.patch` na resposta. O MCP de quem delegou baixa o diff para
  `evidencias/midia/` (fora do git) e diz o caminho; o agente decide aplicar (`git apply`). Espera até 20 minutos e
  divide com a pergunta o limite de 2 por passo. Sem aninhamento: a conversa que responde ou faz uma tarefa não pergunta
  com espera nem delega. O custo conta no teto de gasto do job que delegou (escolha do Victor, `budget.conta_de` e
  `budget.job_spent`); job sem teto (`job_budget_usd` vazio ou 0) delega sem teto.

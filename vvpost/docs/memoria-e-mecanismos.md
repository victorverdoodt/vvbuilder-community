## Memória entre jobs

Cada repositório tem uma memória (`orchestrator/app/memory.py`, tabela `repo_memory`) que vai no prompt do
Planner, do Coder, do Fixer e do Revisor, como "O que a esteira aprendeu neste repositório", antes da parte do job.

Os prompts (`orchestrator/app/prompts/`) põem primeiro o que é igual em todo job do repositório: o papel, as regras, os
gates e a memória. Depois do título `## Este job` vem o que é do job (issue, plano, histórico, falhas, diff). O começo
igual é o que o cache de prompt do provedor reaproveita entre jobs e rodadas.

As entradas da memória:

| Entrada | De onde vem | Vai no prompt |
| --- | --- | --- |
| Convenção | escrita pela equipe em **Repositórios → Memória** (ou `POST /api/repos/<repo>/memory {"text"}`) | sempre |
| Recusa | a nota de quem recusou um job na revisão humana | nos últimos 90 dias |
| Gate que falha de primeira | o gate que falhou na primeira rodada, com o trecho da última falha | quando se repetiu em 2 jobs ou mais |
| Correção que funcionou | o resumo do Fixer na rodada em que esse gate passou | junto do gate |
| Achado do Revisor | achado bloqueante ou importante (mesmo arquivo e mesmo começo de texto contam como o mesmo) | quando se repetiu em 2 jobs ou mais |
| Fato do ambiente | o que o worker viu numa execução (`worker/vvbuilder_worker/fatos.py`): uma forma de comando que falhou por erro de ambiente (comando não encontrado, módulo ausente) e outra da mesma intenção (testes, build, pacotes, interpretador) que funcionou depois; ou um host que só deu erro de conexão | quando 3 jobs confirmaram, até um job contradizer |

O bloco tem até 4.000 caracteres, corta por entrada inteira (as que não cabem viram uma contagem no fim) e passa pela
mesma limpeza das issues (sem CPF, e-mail, telefone nem credencial).

**Área do job.** Falhas de gate e achados do Revisor guardam os arquivos que citam. Quando o job já diz onde mexe (os
caminhos da issue, do plano e do diff), essas entradas só entram se forem da mesma área: as duas primeiras pastas, e uma
área que contém a outra conta (`src` e `src/frete`). Convenções, recusas e entradas sem arquivo entram sempre. O mesmo
achado do Revisor em outra linha do mesmo arquivo conta como a mesma entrada.

**Validade.** Entrada não se apaga quando deixa de valer. **Encerrar** (`DELETE /api/memory/<id>?by=<quem>`) tira do
prompt e deixa no histórico; **Substituir** uma convenção (`PUT /api/memory/<id> {"text", "by"}`) grava a nova e encerra a
antiga apontando para ela. A falha de gate ou o achado que voltam depois de encerrados reabrem a entrada, contando do
zero. `DELETE /api/memory/<id>?definitivo=true` apaga de vez (texto escrito errado). `GET /api/repos/<repo>/memory` traz
as entradas (vigentes primeiro, depois o histórico) e o bloco que vai no prompt hoje.

**Fatos do ambiente.** A ideia é das micro-skills do TokenEconomizer, sem chamada de modelo: cada execução manda o que
viu junto do registro dela, e o texto do fato só preenche um modelo com a forma do comando (programa e subcomando, nunca
os argumentos) e o host, sem nada da saída, que o repositório controla (`` `python -m pytest` falha aqui (comando não
encontrado); use `python3 -m pytest`. ``). O fato é candidato até 3 jobs o confirmarem e é encerrado no primeiro job em
que a forma que falhava funciona, ou o host responde (`ended_by` diz qual job).

**Falha de gate que expira.** A falha de gate registrada conta um job limpo cada vez que o gate passa de primeira num job
da mesma área (ou em qualquer job, se ela não cita arquivo). Com 3 seguidos ela é encerrada sozinha, com o motivo no
histórico; uma nova falha zera a contagem.

**O sonho** (`orchestrator/app/sonho.py`, em sombra). A memória e os fatos do projeto crescem por acréscimo, com a chave
do texto exato: o mesmo achado do Revisor dito com outras palavras vira duas entradas, e o bloco do prompt, que tem teto,
gasta espaço com repetição. De tempos em tempos (com 10 jobs encerrados no repositório ou no projeto desde o último sonho,
ou 24 horas com algum job novo), uma passada sem LLM propõe: **fundir** achados do Revisor, fatos do ambiente e fatos do
projeto que dizem o mesmo (palavras com Jaccard de 0,6 ou mais e os mesmos números e identificadores, para
`0x80048564` nunca se juntar com `0x80048565`; fica a de mais jobs, ou o fato medido); **encerrar** falha de gate ou
achado visto uma vez só e parado há mais de 30 dias, que nunca vai ao prompt; e apontar **conflito**, o fato vigente
parecido com um que caiu, para alguém medir de novo. Convenções e recusas são da equipe e ficam como estão. Por
enquanto só grava em `sonho_sombra` o que faria e os caracteres antes e depois; `GET /api/esteira/sonho` mostra o último
de cada escopo, e `?escopo=repo:dono/r` ou `?escopo=projeto:<id>` o histórico.

**Jobs parecidos.** O Planner (ou o Coder, com `plan_step = nunca`) recebe também até 3 jobs encerrados do mesmo
repositório cuja issue mais se parece com a nova: como cada um terminou (entregue com o PR, parado nos gates, recusado
com a nota de quem recusou), os arquivos que mudou, o resumo do Coder e o gate que falhou de primeira. Assim conta o caso
que aconteceu uma vez só, que as entradas acima (que esperam se repetir) deixam de fora. Duas buscas, juntas por
Reciprocal Rank Fusion (o job que aparece bem nas duas sobe):

| Busca | Como | Pega |
| --- | --- | --- |
| Texto | busca de texto do Postgres em português no título (peso maior) e na issue, índice GIN `jobs_busca`; pelo menos 3 palavras em comum | nome de arquivo, rota, mensagem de erro |
| Sentido | embedding local (`orchestrator/app/embedding.py`, `paraphrase-multilingual-MiniLM-L12-v2` pelo fastembed, ONNX na CPU) na tabela `job_embeddings` do pgvector; cosseno de pelo menos 0,45 (`memory.SIMILAR_MIN_SENSE`; no modelo padrão, pedidos do mesmo assunto dão de 0,53 a 0,72 e os sem relação, 0,17 ou menos) | a mesma coisa dita de outro jeito ("frete chega antes" × "prazo de entrega menor") |

O modelo vem na imagem do orquestrador, baixado no build (`--build-arg EMBEDDING_MODEL=...` troca), e o texto não sai
do contêiner. O banco do Compose é o `pgvector/pgvector:pg16-trixie` (o mesmo Postgres 16, com a extensão, no Debian 13 como o
`postgres:16`; os dados do volume valem igual e a glibc é a mesma, sem "collation version mismatch"). Os jobs antigos ganham o vetor aos poucos, até 50 por consulta, sem passo de migração. Sem o pgvector, sem
o modelo ou com `VVBUILDER_EMBEDDING=off`, fica só a busca de texto. O texto passa pela mesma limpeza. Ficam de fora o
benchmark, os jobs de deploy e os que não terminaram. O evento do passo diz quais jobs entraram, e
`GET /api/jobs/<id>/similar` mostra a lista (com as palavras em comum e o cosseno de cada um), a busca usada e o bloco.

## Mecanismos: o que o agente recebe

Cada coisa que muda o que o agente recebe tem uma chave, para ser medida sozinha num braço do benchmark (a ideia é do
[TokenEconomizer](https://github.com/microsoft/TokenEconomizer), da Microsoft Research, que separou assim o ganho de cada
peça). O orquestrador manda a chave de cada um em todo passo (`orchestrator/app/mecanismos.py`); o que não vem fica ligado,
menos a investigação e os que ainda esperam o braço no benchmark (`codigo`, `verificar`, `contexto`, `navegador`, `cobertura`,
`filtro_saida`, `ferramentas_evidencia`, `indice`, `mcp_enxuto`, `web`, `midia`, `audio`).

| Mecanismo | O que faz |
| --- | --- |
| `ferramentas` | Cada passo carrega só as ferramentas do papel dele (`worker/vvbuilder_worker/ferramentas.py`). Planner, analista e Revisor: `Bash`, `Read`, `Glob`, `Grep`; Coder e Fixer: também `Edit` e `Write`. Fora ficam as de agendamento, tarefas, worktree, notificação e subagentes, que um job sem pessoa nunca usa, e `WebFetch` e `WebSearch`, que o sandbox sem internet não deixa funcionar; `ToolSearch` fica quando há MCP, porque é por ela que o Claude Code carrega as ferramentas do MCP sem mandar as definições em todo turno. No Claude Code é o `--tools`; no OpenCode, a chave `tools` da configuração; o Codex e o Gemini carregam as delas. O MCP do VVPost sobe com `--tools leitura` (Planner, analista) ou `--tools contrato,backend_contract,vvpost_cli,save_docs_project,create_project` (passo spec, Coder, Fixer: o contrato em lote, o CLI que o contêiner do agente não tem, o documento do projeto e o projeto novo; só os nomes que o `mcp.js` da imagem conhece), quando o `mcp.js` conhece a opção. No repositório sem `vvbuilder.json`, o MCP recebe o `DEMO_API_TOKEN` como `VVPOST_SECRET_API_TOKEN` e `API_TOKEN`: os cenários rodam pelo `execute_dry_run`/`execute_flow` com `startApi`, contra a API ao lado do MCP, como no gate 3: a lista inteira do MCP tem uns 45 mil caracteres, que as CLIs que não adiam as ferramentas do MCP mandam em todo turno |
| `mapa` | O mapa do repositório no Planner e no Coder sem plano (`mapa.py`). No TokenEconomizer, um mapa fixo no prompt aumentou o custo em 15 de 30 combinações, por ir em todo turno: o braço sem o mapa diz se o nosso compensa |
| `fatos` | Os fatos do ambiente confirmados no prompt (ver **Memória entre jobs**). O worker observa sempre; a chave só tira os fatos do bloco da memória, para o braço sem eles medir quantas tentativas eles poupam |
| `guarda` | Para o agente que anda em círculo (`worker/vvbuilder_worker/guarda.py`, a ideia do SpiralState do TokenEconomizer). O worker mede cada execução: a chamada de ferramenta mais repetida, o erro mais repetido e o arquivo mais editado, contando as edições pelo shell (`sed -i`, `> arquivo`, `tee`). O envelope é o maior valor de cada medida nas execuções do mesmo passo em jobs entregues do repositório (`mecanismos.envelope`, com pelo menos 5); passou dele com folga e do limite padrão (4 repetições, 4 vezes o mesmo erro, 10 edições do mesmo arquivo), a CLI para e o worker retoma a sessão uma vez com uma nota que só repete o que o próprio agente fez. Na segunda vez segue até o teto de turnos do passo. Não há o juiz pago do TokenEconomizer: na dúvida, deixa seguir. As medidas ficam no registro da execução (`guarda`), com a guarda ligada ou não |
| `similares` | Os jobs encerrados mais parecidos com a issue no Planner e no Coder sem plano (`memory.similar_block`, ver **Memória entre jobs**). O orquestrador põe no prompt; o braço sem eles mede o que valem |
| `investigacao` | O modo de investigação (ver **Modo de investigação**): o REA (com a nota dos kits da imagem, ver **Kits** em [Agentes](agentes.md)), nas execuções com modelo DeepSeek (`worker/vvbuilder_worker/mcps.py`). É o único desligado por padrão: liga de propósito no job, nas regras ou na rodada. A rodada com ele contra a mesma sem ele diz o que o REA resolve e quanto o catálogo extra custa |
| `codigo` | O MCP `codigo` (`worker/vvbuilder_worker/codigo_mcp.py`) em todo passo de agente, para qualquer modelo: `buscar_codigo` (por sentido e por palavra no índice do commit), `simbolos`, `definicao` e `referencias` (pelo tree-sitter, na pasta como está). Desligado por padrão até o braço dele ganhar no benchmark; o braço justo é `{"codigo": true, "mapa": false}` contra a rodada com o mapa (veja **Índice do código**) |
| `verificar` | O MCP `verificar` (`worker/vvbuilder_worker/verificar_mcp.py`) no Coder e no Fixer, para qualquer modelo: `verificar()` roda, enquanto o agente edita, os grupos de `test.grupos` ligados aos arquivos mudados (com a porta e os segredos gerados; o que precisa do Postgres dos gates fica de fora, com o aviso) e confere a `forma`, com o fim da saída de cada grupo; `verificar(tudo=true)` roda a suíte. O Codex recebe `tool_timeout_sec=600` para ele. Desligado por padrão até o braço dele ganhar no benchmark (menos rodadas do Fixer contra os testes a mais no passo) |
| `contexto` | O contexto exato da falha: o Fixer recebe as linhas que as falhas dos gates citam (`{{trechos_falha}}` do `fix.md`, `worker/vvbuilder_worker/trechos.py`; a pilha com caminho do sandbox vira relativa, e a função curta em volta entra inteira) e o Revisor recebe o diff com a função inteira em volta de cada mudança (`git diff --function-context`, quando cabe em 3× o diff e 60 mil caracteres). Desligado por padrão até o braço dele ganhar. O cache de prompt por CLI, passo e sessão retomada sai em `GET /api/metrics` (`cache`) |
| `navegador` | O MCP `navegador` (`worker/vvbuilder_worker/navegador_mcp.py`, com o Chromium do Playwright da imagem em `navegador.mjs`) no Coder, no Fixer e no Revisor: `subir_app()` sobe o `app` do `vvbuilder.json` no sandbox (porta e segredos gerados, saúde no `health`; o que precisa do Postgres dos gates fica de fora) e `abrir`, `clicar`, `preencher`, `teclar`, `ler` e `esperar` devolvem a página como árvore de acessibilidade; `avisos()` traz os erros do console e as requests que falharam, e `tela(nome)` salva o PNG em `.vvbuilder/navegador/`. Só endereço local. Desligado por padrão até o braço dele ganhar nos itens de tela |
| `compactar` | O Fixer só continua a sessão anterior enquanto o contexto dela cabe no limite (regra `compactar_limite`, 60 mil tokens por padrão) e com o mesmo modelo (a família: `sonnet` e `claude-sonnet-…` são o mesmo); senão, começa sessão nova, que leva a passagem entre etapas, o caderno do item, o plano, as falhas e o histórico das rodadas (`orchestrator/app/compactar.py`, com o evento do porquê no job). Antes, a sessão só era descartada quando mudava a CLI. O contexto é o último pedido ao modelo com o cache, que o worker grava em `contexto` no registro da execução (Claude Code e OpenCode); sem ele, 2 × a entrada total ÷ os turnos. No job 186, o fix-2 em Opus releu 676 mil tokens da sessão do fix-1 e custou US$ 0,91. Ligado por padrão desde 06/11: no benchmark sintético foi a única receita que não regrediu em nenhum tipo de tarefa (vvbuilder#279), e o Victor aprovou; o risco de perder um detalhe que só estava no histórico é o que a comparação sombra × real vai medir. Desliga por repositório com a regra `mecanismos: {"compactar": false}` |
| `fix_delta` | O Fixer que continua a sessão anterior recebe só as regras do papel (o começo do `fix.md`, curto, porque a sessão pode ser a do Coder) e o que é novo na rodada: as falhas, os trechos que elas citam, o ciclo curto, a passagem e as notas do gerente (`worker/vvbuilder_worker/passo_codigo.py`, `delta_da_retomada`). A issue, o plano e o mapa já estão na sessão. Se a sessão não abrir, ou se a cota levar o passo a outro modelo, a execução nova recebe o prompt inteiro. No levantamento de 07/11 (7 dias, 1.817 execuções), o prompt do Fixer do DW3 tinha ~100 mil caracteres e ia inteiro a cada fix, inclusive nos retomados. Ligado por padrão (o Victor aprovou os cortes de leitura). Dois riscos medidos: a sessão que a própria CLI resumiu pode ter perdido um detalhe da issue ou do plano (o prompt diz para reler só o arquivo que faltar); e a sombra do D14 (retomar × sessão nova, `sessao.py`) passa a comparar braços com prompts de tamanho diferente por construção, então o ganho do retomar inclui o do `fix_delta`. No mesmo corte, sem chave: o prompt até 120 KB vai no argumento da CLI (`argumento.py`; o limite do Linux é 128 KiB por argumento), e não mais num arquivo que o agente relia em 5 páginas; e o gate de saída longa manda, além do caminho do log, o índice das linhas com cara de falha pelo número (`passo_gates.indice_log`, até 30), para o Fixer ler só o trecho com `sed -n` em vez de montar o mesmo resumo com 5 a 7 `grep` |
| `passagem_literal` | O Fixer que começa sessão nova recebe, além da passagem resumida, as trocas literais das últimas execuções do Coder e do Fixer no job: o texto do agente, cada ferramenta com a entrada e a saída cortadas, e as falhas marcadas (`orchestrator/app/passagem_literal.py`, das mais novas às mais velhas até 64 mil caracteres e 4 execuções; o worker põe o bloco em `passo_codigo.py`). Retomado, não entra, porque a sessão já tem as trocas. É a ideia do t3code de passar a conversa em vez do resumo; desligado por padrão, braço da campanha (prazo em entrada-e-prazos). |
| `canal` | O canal do job ([decisão 2](decisoes/0002-canal-do-job.md)): o MCP canal em todo passo de agente (`canal_ler`, `canal_postar` com anexos da pasta do job, `canal_responder`, `canal_anexo`; `worker/vvbuilder_worker/canal_mcp.py`, pela rota `/canal` do portão, que escreve com o passo do job e não com o que o agente disser) e, no começo de cada passo, as mensagens do canal que o papel ainda não viu e as perguntas e os achados abertos para ele, marcados como registro de outro agente (`orchestrator/app/canal.py`, até 8 mil caracteres). Desligado por padrão até o braço dele ganhar. |
| `canal_espera` | A pergunta com espera do canal ([decisão 2](decisoes/0002-canal-do-job.md), fase 3): `canal_perguntar(para, texto)` abre uma conversa em modo leitura do papel que responde, com o checkpoint, o agente e os mecanismos do job, e devolve a resposta ao agente que perguntou (`orchestrator/app/canal_espera.py`). Até 2 por passo e 10 minutos; passou disso, a pergunta fica aberta no canal. Só vale com o `canal`. Ligado por padrão. |
| `sistema_coder` | O prompt próprio do Coder (`orchestrator/app/prompts/sistema_coder.md`) no lugar do prompt de código do Claude Code, no `code` e no `fix` (`esteira.sistema_padrao`), quando o agente da esteira não põe outro (`prompt_sistema: anexar` ou `substituir`) nem pede o da CLI (`prompt_sistema: cli`); outras CLIs e o braço puro do SWE-bench ficam como estão. Ligado por padrão: na [bancada](benchmark.md#bancada-do-prompt-de-sistema-do-coder) acertou o mesmo que o da CLI e custou 11% menos. |
| `cobertura` | Os nomes com cara de código que a issue cita (entre crases, caminhos de arquivo, rotas, CamelCase e snake_case, até 30) e que o repositório não tem, nem como arquivo versionado nem no conteúdo (`git grep -F`, sem modelo), vão no fim do prompt do Planner como "Cobertura da issue" (`worker/vvbuilder_worker/cobertura.py`). O Planner decide se cada um é coisa nova a criar, outro nome para algo que existe (e diz qual no plano) ou uma dúvida que muda o resultado, e só nesse caso termina com `Decisão:`. Sem nome de fora, o prompt fica igual; o log do passo diz quantos nomes apareceram. Da rota, procura o pedaço literal mais longo (`/pacientes/{id}/medicoes` procura `medicoes`). A ideia é o `check_answerable` do Auto-Ontology da NVIDIA: conferir de graça se o que o pedido nomeia existe antes do passo caro. Desligado por padrão até o braço dele ganhar |
| `filtro_saida` | O portão do worker (`worker/vvbuilder_worker/filtro_saida.py`) corta o resultado de ferramenta acima de 10 mil tokens (35 mil caracteres) antes de ele ir ao modelo: 40 % do começo e 40 % do fim em linhas inteiras e, no lugar do meio, uma nota com quantas linhas saíram e até 20 delas com cara de erro (`error`, `fail`, `assert`, `traceback`...). Vale para o `tool_result` da Anthropic, o `role: tool` da OpenAI e o `function_call_output` da Responses API; o resto do corpo passa como veio. É determinístico, então a conversa reenviada em cada turno continua igual e o prefixo do cache não quebra. O resultado do passo traz a conta (`filtro_saida`: chamadas, cortes, caracteres antes e depois). Fase 2 do orquestrador token-eficiente; desligado por padrão até o braço dele ganhar |
| `ferramentas_evidencia` | As embutidas do papel ficam só as que o registro mostra em uso: o orquestrador manda no passo as ferramentas que ao menos 5 % das últimas 200 execuções do mesmo passo no repositório chamaram (`mecanismos.evidencia`, com no mínimo 20 execuções; com menos, a lista do papel inteira), e o worker corta as do papel que não estão nela, sem tirar o núcleo (`Bash`, `Read` e `Grep` na leitura; `Bash`, `Read` e `Edit` na escrita). `GET /api/repos/<repo>/ferramentas` mostra, em sombra, a lista que iria em cada passo (`evidencia`). Fase 2; desligado por padrão até o braço dele ganhar |
| `indice` | Os arquivos prováveis para a issue, no fim do prompt do Planner e do Coder sem plano, como "Arquivos prováveis (índice do projeto)" (`orchestrator/app/contexto/indice.py`). O índice é próprio e sai só do registro, sem modelo nem vetor: cada arquivo vira um documento com as palavras do caminho e as das issues dos jobs que o tocaram (o que os agentes abriram ou mudaram no code e no fix), e os arquivos tocados no mesmo job ficam ligados num grafo. A busca é BM25 com os caminhos que a issue cita como sementes fortes, seguida de PageRank personalizado no grafo, que traz o arquivo que costuma andar com os achados mesmo sem palavra em comum (o repo map do Aider faz o mesmo sobre os símbolos). `GET /api/esteira/indice?repo=<repo>` é o replay de graça: para cada job, o índice só com os jobs de antes, o recall dos 10 primeiros contra os arquivos que o agente tocou, o do prompt de hoje e os arquivos que o índice acharia e o prompt não citava (cada um, uma busca de 2.500 tokens poupada). `GET /api/repos/<repo>/indice?q=<texto>` mostra a lista. Desligado por padrão até o braço `indice` ganhar |
| `mcp_enxuto` | O MCP do VVPost sobe com `--enxuto` (vvpost-community #147): o `tools/list`, que vai em todo turno nas CLIs que não adiam as ferramentas do MCP, traz de cada ferramenta só a primeira frase e o tipo de cada argumento (de 47 mil para 12,6 mil caracteres, −73 %), e a ferramenta `describe_tool` devolve a descrição e o schema completos quando o agente vai usar uma. A validação segue com o schema inteiro. Com um `mcp.js` que não conhece a flag, o MCP sobe como antes. Fase 2c; desligado por padrão até o braço `mcp_enxuto` ganhar |
| `enxuto_ponte` | O `tools/list` acima de 16 KB de um MCP externo chega ao agente com a primeira frase e os tipos dos argumentos, e a ferramenta `descrever_ferramenta`, que a ponte responde sozinha, traz o resto (`enxuto_mcp.py` no worker). O do VVPost fica de fora (é o `mcp_enxuto`), e o servidor que já tem um `descrever_ferramenta` fica com o dele. No DW3, o catálogo do REA (305 KB) ia inteiro em cada turno, sem chamada. Ligado por padrão (08/11); o núcleo dos MCPs mostra as execuções enxutas, os tokens poupados e os `descrever_ferramenta` por execução |
| `sob_demanda` | O MCP que o núcleo achou ocioso no repositório (`mcp:<nome>@<repo>` em guarda) fica nos passos com três ferramentas da ponte: `ferramentas(filtro)` lista os nomes com a primeira frase, `descrever_ferramenta(nome)` traz o esquema e `chamar(nome, argumentos)` vira a chamada do servidor (`enxuto_mcp.SobDemanda` no worker). Uns 300 tokens por turno no lugar do catálogo (76 mil no REA), e o item raro que precisa dele ainda o tem. Desligado, o MCP sai do repositório como antes. Ligado por padrão (08/11) |
| `web` | O agente busca e lê a internet sem o sandbox ganhar saída: o MCP web (`worker/vvbuilder_worker/web_mcp.py`) tem `buscar_web(consulta)` (a página HTML do DuckDuckGo, sem chave, até 8 resultados) e `ler_pagina(url)`, que chamam a rota `/web` do portão. O portão faz o pedido com as regras de `web.py`: só GET, sem cookie nem autenticação; o nome tem de resolver só para endereços públicos (nada de rede interna, loopback, link-local ou metadados da nuvem), a conexão vai ao endereço conferido e cada redirecionamento é conferido de novo; a URL que carrega uma chave do worker ou um token de job é recusada; baixa até 2 MB e devolve o texto limpo, cortado em 20 mil caracteres. Cada leitura entra no resultado do passo (`web`). Desligado por padrão até o braço `web` ganhar |
| `midia` | O MCP `midia` (`worker/vvbuilder_worker/midia_mcp.py`), para qualquer modelo: o agente que não vê nem ouve mede o que gravou. `inspecionar(arquivo, detalhes)` devolve forma (duração, largura, altura, fps, canais) e, com `detalhes`, trechos pretos, quadros congelados, cortes de cena, movimento médio, loudness (LUFS) e silêncios, tudo pelo ffmpeg; `quadros(arquivo, instantes)` tira PNGs em `.vvbuilder/midia/` para o `visao` ler; `ocr(quadro)` lê o texto da tela (tesseract); `transcrever(arquivo)` escreve a fala com os tempos (faster-whisper); `falar(texto, saida)` gera a narração offline da prévia (Piper, voz `pt_BR`); `previa(entrada, saida, altura, fps)` recorta uma versão leve para olhar. Só dentro da pasta do job, sem rede; o que a máquina não tem diz a ferramenta que falta (vem de um kit, ver **Kits** em [Agentes](agentes.md)). Desligado por padrão: a receita ou o projeto de uma entrega de mídia liga |
| `audio` | O MCP `audio` (`worker/vvbuilder_worker/audio_mcp.py`): voz e música de verdade pela rota `/audio` do portão (`audio.py`), com as chaves do worker (`ELEVENLABS_API_KEY`; `SUNO_API_KEY` e `SUNO_API_URL` para a música). `vozes()` lista as vozes da conta; `voz(texto, saida, voz, modelo)` gera a narração (ElevenLabs `eleven_multilingual_v2`, até 5 mil caracteres); `musica(descricao, saida, duracao_s, instrumental)` gera a trilha: pelo Suno quando há chave (API no contrato do sunoapi.org, esperando o `record-info`), senão pela Eleven Music. Só grava `.mp3` dentro da pasta do job; o sandbox não ganha saída. Teto de `audio.TETO` (40) chamadas por passo (ou `audio_max` do projeto), e o uso vira uma execução do passo com o agente `audio` (caracteres e faixas, sem tokens), no custo do job e do projeto. Desligado por padrão: a receita ou o recurso `voz` do projeto liga |

As regras do painel (`PUT /api/settings {"mecanismos": {"mapa": false}}`) desligam um mecanismo em todos os jobs; uma
rodada do benchmark (`"mecanismos"`) desliga só nela.

**Uso por ferramenta.** Cada execução grava as ferramentas que carregou (o Claude Code diz no início) e quantas vezes
chamou cada uma. `GET /api/repos/<repo>/ferramentas` soma as últimas 200 execuções do repositório por passo: as
chamadas de cada ferramenta e as carregadas que nenhuma execução chamou, que são as candidatas a sair da lista do papel.

### Índice do código: o MCP codigo

Com o mecanismo `codigo` ligado, o worker monta o índice do commit do job antes do passo de agente, numa thread (o passo
não espera), e o agente recebe o MCP `codigo`:

- **Trechos e símbolos** (`worker/vvbuilder_worker/codigo.py`): o tree-sitter da imagem (`/opt/codigo`, com as
  gramáticas baixadas no build, porque o sandbox não tem rede) corta cada função, classe e método de até 80 linhas e
  cobre o resto em janelas de 60. Sem ele, valem as expressões do mapa. Ficam de fora dependências, build e gerados; os
  testes entram.
- **Por blob** (`orchestrator/app/codigo.py`): o worker manda o caminho e o blob de cada arquivo, o orquestrador responde
  os blobs que ainda não tem, e só esses são cortados e passam pelo embedding local da memória (no pgvector). Um commit
  novo só reindexa o que mudou. Ficam os 3 últimos índices de cada repositório.
- **A busca** junta o vetor e o texto do Postgres (palavras dos identificadores quebradas em camelCase e snake_case, com
  o caminho e o símbolo pesando mais) por Reciprocal Rank Fusion. Ela vai do sandbox ao portão (`/codigo/<token>`), que
  repassa ao orquestrador com o job do token: um job só busca no repositório dele. Sem o índice pronto, responde do
  último pronto, com o aviso.
- `simbolos`, `definicao` e `referencias` não saem do sandbox: leem a pasta do job como está agora (o `git grep` acha os
  arquivos, o tree-sitter acha as definições).

`GET /api/repos/<repo>/codigo` lista os índices do repositório (commit, estado, arquivos e trechos).

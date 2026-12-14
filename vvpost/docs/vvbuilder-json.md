## Repositórios que não são Node: vvbuilder.json

Sem `vvbuilder.json` na raiz, os gates rodam `npm test` e sobem a aplicação com `npm start` (porta em `PORT`,
saúde em `/health`). Com ele, o repositório diz como testar e subir, e de quais serviços precisa:

```json
{
  "services": { "postgres": { "database": "app" } },
  "setup": [{ "command": ["dotnet", "build", "-c", "Debug"] }],
  "test": { "command": ["dotnet", "test", "--no-build"], "env": { "TEST_DB": "{{postgres.npgsql}}" } },
  "app": {
    "command": ["dotnet", "run", "--project", "src/Api", "--no-build"],
    "health": "/health",
    "env": { "ASPNETCORE_URLS": "http://0.0.0.0:{{port}}", "ConnectionStrings__Db": "{{postgres.npgsql}}", "Admin__Senha": "{{secret.admin}}" }
  },
  "contract": { "secrets": { "API_SENHA": "{{secret.admin}}" } }
}
```

- `services.postgres`: um Postgres descartável por rodada (`initdb` numa pasta temporária, porta livre), apagado no
  fim. `{{postgres.host}}`, `.port`, `.user`, `.password`, `.database`, `.npgsql` e `.url` levam os dados dele.
- `{{port}}` é a porta livre da aplicação; ela precisa ouvir em `0.0.0.0` para o Execution Runner alcançá-la.
- `{{secret.<nome>}}` é um valor aleatório da rodada (por exemplo a senha de um admin semeado), com maiúscula, minúscula, dígito e `-`, para passar na política de senha da aplicação; `contract.secrets`
  o entrega aos cenários do VVPost. Segredos e a senha do Postgres saem mascarados no log.
- Comandos são listas (sem shell). A imagem do worker traz Node 22, .NET 10 e Postgres.
- `forma` (opcional) é o gate **Forma do código**, que roda antes dos testes: nenhum arquivo das `extensoes` em `pastas`
  passa de `tetoKb` (fora o que contém um dos textos de `ignorar`, como `/Infra/Migrations/`; `bin`, `obj`,
  `node_modules` e gerados ficam sempre de fora) e, com `mapa`, cada arquivo de `<areas>/<Área>/` aparece entre crases
  na linha `- <Área>: ` do `arquivo` (ex.: o mapa da API no `AGENTS.md`). O prompt do Coder e do Fixer traz a regra, e
  a falha diz o que dividir e o que pôr no mapa. Arquivo pequeno e mapeado é para o agente abrir só o caso de uso que
  interessa: no benchmark do `acme-api`, dividir em até 10 KB com o mapa custou de 3% a 41% menos por tarefa que os
  slices inteiros e de 19% a 73% menos que o DDD.

  ```json
  "forma": { "tetoKb": 10, "pastas": ["src", "tests"], "extensoes": [".cs"], "ignorar": ["/Infra/Migrations/"],
             "mapa": { "arquivo": "AGENTS.md", "areas": "src/Api/Features" } }
  ```
- `midia` (opcional) sobe o teto de `evidencias/midia/` para a entrega que é mídia: `{"max_arquivo_mb": 200, "max_job_mb": 600,
  "max_arquivos": 60}`, até o teto da máquina (ver **GIF e vídeo como evidência** em [Operação](operacao.md)). Sem ele,
  20 MB por arquivo, 60 MB no job e 20 arquivos.
- O que os comandos dos gates gravam em arquivos versionados (um JSON que a build regera, uma evidência com o sha do
  binário) volta ao que o agente deixou depois dos gates: não entra no diff do Revisor nem no PR, e o log do passo lista
  os arquivos. `gates_gravam` (opcional) lista os que os gates podem gravar no item, em globs (`["vvpost/openapi/*.json"]`).
- `sandbox` (opcional, só no modo local): `"workspace"` deixa de pé, entre os jobs do repositório, os caches de
  download, os navegadores do Playwright, o cluster do Postgres e um espelho do Git; o padrão `"job"` é um sandbox
  por job. Ver **Ambiente por workspace** em [Sandbox](sandbox.md).

### Cache dos testes entre itens de um projeto

Num projeto longo, cada item roda de novo a suíte inteira dos marcos já provados. Com `test.grupos`, o
`vvbuilder.json` divide a suíte em grupos, cada um com o comando e os arquivos de que depende:

```json
"test": { "grupos": [
  { "nome": "emulador", "command": ["make", "test-emu"], "depende": ["src/emu/**", "tests/emu/**"] },
  { "nome": "rede", "command": ["make", "test-rede"], "depende": ["src/net/**", "tests/net/**"] }
] }
```

Desligado por padrão. Liga por projeto (`cache_gates: true` no `POST`/`PATCH /api/projetos`, ou o campo no painel;
`null` segue o repositório) ou por repositório (`cache_gates: true` no `desenvolver` do `esteira.yaml`). Com ele ligado, o
worker, fora do sandbox, calcula a chave de cada grupo (o `vvbuilder.json`, o grupo, a imagem do worker, o emulador, os
arquivos da entrada e os que casam com `depende`) e pula o grupo que já passou com a mesma chave, com "reaproveitado do
job #N" no log. O cache fica em `<WORKER_DATA>/gate-cache.json`, que o sandbox não monta: o agente não grava nem forja
acerto. Só passagens entram, até `cache_gates.MAX_ENTRADAS` (2000) entradas. Mudar o `vvbuilder.json` ou o comando
invalida tudo. Item com `marco: true` no backlog e o último item do projeto rodam a suíte inteira, sem cache, na primeira
passada. Nas rodadas de correção desses itens, os grupos que já passaram com os mesmos arquivos ficam de fora até os que
mudaram passarem: a falha aparece sem esperar a suíte, e a passada que passa roda a suíte inteira, sem cache, antes da
revisão (`"incremental": true` no resultado). Acertos e segundos poupados aparecem na carga do worker no `/api/state` e no
painel.

`"paralelo": 3` no `test` roda até três grupos ao mesmo tempo (de 1 a 8; padrão 1, um a um), cada um com o seu comando,
a sua saída (as linhas ao vivo com `[nome]` na frente) e o seu resultado, na ordem do manifesto. O cache segue por grupo.
Só ligue com grupos que não disputam porta, banco ou pasta de build. Com `paralelo` maior que 1, a suíte inteira (cache
desligado, a passada sem cache do marco) também é a soma dos grupos, rodados juntos, em vez do `test.command`: os grupos
precisam cobrir a suíte. `"maximo_no_worker": 2` num grupo (de 1 a 8) limita quantos jobs do mesmo worker rodam esse
grupo ao mesmo tempo (o pesado, como o resto-recomp do DW3, que em quatro sandboxes juntos disputava a CPU): cada vaga é
um arquivo com `flock` na pasta `vagas/<repo>` do worker, que os sandboxes do repositório veem em `/vagas`. Quem não acha
vaga espera (o log diz quanto, e o grupo leva `espera_vaga` no resultado), até 1 h; passado isso, roda sem ela. Sandbox
criado antes da atualização não tem a pasta e roda sem o limite. O limite que vale é o menor entre o da branch e o do `vvbuilder.json`
da principal (o orquestrador lê o da principal pelo GitHub e manda no passo): a branch aberta antes de o limite entrar
na principal também espera a vaga.
`"lote": true` num grupo o deixa para o trem de merge do projeto (o pesado roda uma vez por lote de PRs, não em cada
item); sem o trem ligado, o grupo roda como os outros.

Na fila, o passo mais perto da entrega sai primeiro: a revisão, depois a correção, e só então o código ou o plano de um job
novo (deploy, release, docs e análise continuam na frente).

### Preparo do repositório: o caro sai do job

O que é caro e não muda de um job para o outro (a análise do Ghidra, a build da principal) o repositório declara no
`vvbuilder.json`, e o worker prepara uma vez a partir da branch principal (`worker/vvbuilder_worker/preparo.py`):

```json
"preparar": [
  { "nome": "ghidra", "command": ["tools/ghidra/analisar.sh"], "depende": ["tools/ghidra/**"], "timeoutSeconds": 3600 },
  { "nome": "build", "command": ["make", "-j4"], "depende": ["src/**", "Makefile"] }
],
"ccache": true
```

Vale sempre o `vvbuilder.json` da principal, não o do branch do job: um job retomado de um branch anterior ao preparo
também o ganha (o worker confere a principal de 10 em 10 minutos, por um fetch na pasta do job). Se o `vvbuilder.json`
da principal não abre (um bloco inválido em `preparar` ou `oraculo`), o passo segue sem preparo, ccache e oráculo, e o
motivo aparece nos eventos do job, não só no log.

Todo passo do job e todo preparo têm `/build-cache` gravável (`VVBUILDER_BUILD_CACHE`), no mesmo caminho absoluto. No
preparo, `/build-cache/<nome>` é a própria saída (a mesma pasta de `/saida`). No job, é `work/job-<id>/.build-cache`, que
sai com a pasta do job e aparece em `build_cache_gb` no disco do worker. Com `"semear": true` no item (ou
`"/build-cache/<nome>"`), o worker copia a geração pronta para `/build-cache/<nome>` do job antes do passo, uma vez por
job (`cp --reflink=auto`). Assim, a build feita no preparo nesse caminho, com o `CMakeCache.txt` e os marcadores que
guardam caminhos absolutos, segue valendo no job e só refaz o que mudou. Antes dos gates, se outra geração ficou
pronta depois da semente (o preparo em segundo plano terminou no meio do job), a semente é trocada por ela, e os arquivos
do job que diferem da fonte da geração (o commit fica em `.<gen>.commit`; sem ele, todos os versionados) ficam com a data
de agora, para a build por data refazer o que o job mudou. O sandbox de um job criado antes da atualização
não tem o `/build-cache`; os jobs novos têm.

Também antes dos gates, o worker confere as builds do CMake da pasta do job e do `/build-cache` (até quatro pastas
abaixo). Se o `CMakeCache.txt` aponta o gerador, um compilador, o launcher ou as ferramentas do link para um caminho
absoluto que não existe no sandbox dos gates (um venv em `/tmp` do passo do agente, por exemplo), a entrada passa a
apontar para a ferramenta de mesmo nome no `PATH` (sem ela, sai do cache) e a detecção das ferramentas
(`CMakeFiles/<versão>/`) é apagada. O resto do cache fica, com os `-D` da configuração. Como o cache ficou mais novo
que o `build.ninja` ou o `Makefile`, até um `cmake --build` sozinho reconfigura antes de compilar, e os objetos já
compilados e o ccache continuam valendo.

Item de otimização (cache, build que só acelera) pode levar `"bloqueia": false`. Com a chave nova, o preparo roda em
segundo plano, numa cópia própria da principal e numa vaga própria (`preparo.FUNDO` por worker, padrão 1), e o
passo segue com a geração anterior, ou sem nenhuma na primeira vez, até a nova ficar pronta. Um passo seguinte, com o
preparo ainda rodando, não começa outro. O padrão (`true`) é esperar, como antes. Ligar ou desligar o `bloqueia` não
muda a chave.

Antes de um passo no sandbox, o worker atualiza a sua cópia da principal (`<WORKER_DATA>/preparo/<repo>/fonte`, que o
agente nunca toca) e roda cada item cuja chave mudou num contêiner próprio, sem rede: a fonte em `/fonte` (diretório
de trabalho), a saída em `/saida` (`VVBUILDER_PREPARO_SAIDA`), a entrada (ROM e BIOS) só leitura e os preparos
anteriores em `/preparo`. A chave junta o item, a imagem do worker, a entrada e os arquivos do `depende` (sem ele, o
commit da principal). Com `"ferramentas"` no item, uma lista de globs absolutos de arquivos da imagem
(`["/opt/ghidra/Ghidra/application.properties", "/opt/ghidra/Ghidra/Extensions/*/extension.properties"]`), esses arquivos
entram na chave no lugar do nome da imagem. Assim, uma atualização do VVBuilder que mantém as ferramentas não refaz o
preparo. O resultado vira uma geração nova e o nome passa a apontar para ela de uma vez; as velhas saem
`preparo.GUARDA_H` (6) horas depois de trocadas. Nos passos do job, `/preparo/<nome>` é só leitura
(`VVBUILDER_PREPARO` diz onde): o comando vem sempre da principal, nunca da branch do job, e o agente não muda o que os
gates leem. Item que falhou deixa o passo seguir como antes. A mesma chave volta a ser tentada em
`preparo.RETRY_H` (6) horas quando o comando falhou, e em `preparo.RETRY_TRANSITORIA_S` (600) segundos quando
a falha foi da infraestrutura: o contêiner morto pela memória ou por um sinal (137, 143), o Docker que não subiu (125), o
disco cheio ou o tempo esgotado. A pausa para atualizar não interrompe um preparo em curso: o passo para logo depois dele,
e a drenagem fica pronta quando ele termina. Memória e CPU do
contêiner: `preparo.MEMORIA` (4g) e `preparo.CPUS` (2). Só no modo docker do sandbox.

`ccache: true` liga o cache de compilação, no formato `file:` do ccache: o preparo grava no confiável
(`/preparo/ccache`); os passos dos agentes leem dele e gravam no próprio (`/ccache`); os gates e as evidências leem só o
confiável (`CCACHE_REMOTE_ONLY`), porque o dos agentes passou pela mão do agente. O `CMAKE_C_COMPILER_LAUNCHER` e o
`CMAKE_CXX_COMPILER_LAUNCHER` já vêm como `ccache`, com o `CCACHE_BASEDIR` na pasta do repositório; uma build que não
usa CMake chama o `ccache` ela mesma. Preparados, reaproveitados, falhas e segundos aparecem na carga do worker. Com
`"ccache": {"basedir": "/build-cache"}` o `CCACHE_BASEDIR` é o mesmo no preparo, nos agentes e nos gates (o ccache aceita
uma pasta só), o que serve à build feita em `/build-cache/<nome>` nas duas pontas. `"/"` é recusado: o ccache não
reescreve caminho nenhum com ele (0 acertos no DW3 com o cache confiável cheio). Nos gates, o
log do passo traz a taxa de acerto (`[ccache] gates: N acerto(s) ... X%`) e o resultado leva `ccache`. O locale fica fora da chave nas
três pontas (`CCACHE_SLOPPINESS=locale`): o `LANG` diferente entre o sandbox do preparo e o do job mudava a chave sem
mudar o objeto (DW3, 04/11: 3 a 4% de acerto com o mesmo comando). As entradas que o preparo gravou antes disso não casam;
vale a partir da próxima geração. `"debug": true` no `ccache` grava o `.ccache-input-text` de cada compilação nas duas
pontas (`<geração>/.ccache-debug` no preparo, `$TMPDIR/ccache-debug` nos gates), para comparar o que entrou na chave.

O preparo não tem rede. Uma build que baixa dependências de sha fixo declara os arquivos no item, e o worker baixa antes,
confere o sha256 e monta só leitura em `/baixados` (`VVBUILDER_BAIXADOS`). O arquivo que não confere derruba o item, e cada
um baixa uma vez por máquina (`worker/vvbuilder_worker/baixar.py`):

```json
{ "nome": "recomp", "command": ["python3", "tools/recomp.py", "--offline"], "depende": ["tools/recomp.py"],
  "baixar": [{ "url": "https://codeload.github.com/o/r/tar.gz/<sha>", "sha256": "<64 hex>", "nome": "r.tar.gz" }] }
```

`cmake` 4.4.4 e `ninja` 1.13.2 vêm na imagem (pelo pip, `CMAKE_VERSION` e `NINJA_VERSION` no Dockerfile; o cmake 3.25 do Debian ficou de fora). Uma build que fica fora da pasta do repositório, com caminhos absolutos que o ccache não
casa, pode deixar o diretório de build pronto na saída do preparo (`/saida`). Os gates o leem em `/preparo/<nome>`, só
leitura: o grupo de teste copia para uma pasta gravável, ou aponta a build para ele pelo `env` do grupo.

### Oráculo de projeto: o Ghidra e o jogo fora do sandbox do agente

Com o preparo do Ghidra pronto, o repositório liga o oráculo no `vvbuilder.json` da principal
(`worker/vvbuilder_worker/ext_oraculo.py`):

```json
"oraculo": {
  "ghidra": { "preparo": "ghidra", "pasta": "", "projeto": "DW3", "programa": "SLUS_012.91" },
  "emulador": { "bios": "SCPH1001.BIN", "iso": "dw3.cue" }
}
```

No primeiro passo de agente de um item de projeto, o worker sobe um contêiner por projeto, nesta máquina
(o serviço do projeto, `servico_projeto.py`, com as rotas de `oraculo_servico.py` e a imagem do worker). Ele fica numa rede interna só dele e do portão, sem rota para fora. Tem:

- o preparo, a ROM e a BIOS só leitura;
- o caderno do projeto, onde estão os save states dos itens;
- uma chave que só o worker conhece.

O contêiner cai depois de `oraculo.OCIOSO_MIN` (30) minutos sem pedido, na drenagem sem passo rodando, ou é
recriado quando a configuração, a geração do preparo do Ghidra ou a imagem mudam. Memória e CPU:
`oraculo.MEMORIA` (4g) e `oraculo.CPUS` (2). Vale só no modo docker. `VVBUILDER_ORACULO=0` desliga.

O agente usa o MCP `oraculo`, que entra sozinho no passo, para qualquer modelo, mesmo fora do modo de investigação.
Ele tem três ferramentas:

- `ghidra(modo, alvo, n)`: `decompilar`, `desmontar`, `xrefs` e `simbolos`, no `analyzeHeadless` com uma cópia do
  projeto, `-readOnly -noanalysis` e o script `ghidra/VVOraculo.java`. `ORACULO_GHIDRAS` (2, no serviço do oráculo) limita quantos
  rodam juntos e `ORACULO_GHIDRA_MAXMEM` (2G) dá a memória.

  Com overlays: o preparo do repositório pode importar cada overlay numa pasta do projeto (uma por slot), na base
  dele, e deixar um `overlays.json` no projeto (`{"overlays": [{"programa", "pasta", "base", "tamanho"}]}`). Assim, um
  endereço que cai num slot também é respondido pelos overlays que o cobrem, numa rodada do `analyzeHeadless` por
  pasta, e cada resposta vem com o nome do programa. O `simbolos` procura em todos os slots, e `programa`
  (`CARDGAME.PRO`) pede um só. No DW3, os agentes procuravam rotinas do CARDGAME e do FIGHTSTG no executável
  principal e voltavam sem nada.
- `recomp(alvo, segmento)`: o C gerado de uma recompilação estática (`oraculo_recomp.py`), quando o repositório liga
  `"recomp": {"preparo": "build-recomp", "gerado": "src/generated"}` (o glob da pasta, dentro do preparo). Devolve a
  função `f_<SEG>_<ENDEREÇO>` de cada segmento que a tem, com quem a chama (direto e por `dw3_call`) e o que ela
  chama. O índice é montado uma vez por geração do preparo.
- `rodar_jogo(state, quadros, lua, ler, capturar, salvar)`: um PCSX-Redux sem tela por pedido, a partir de um save
  state do caderno do item. Roda o Lua do agente (que pode definir `vvQuadro(n)`) e, no último quadro:
  - devolve as regiões da RAM pedidas (até 64 KB);
  - grava a tela como PNG na pasta do job;
  - com `salvar`, grava um save state novo no caderno do item.

  `ORACULO_EMULADORES` (2) limita quantos emuladores rodam juntos. A rodada termina antes de o cliente MCP
  da CLI desistir (60 s no OpenCode): `ORACULO_RODAR_TIMEOUT` (50 s) por tempo de parede, e o MCP espera
  57 s. Sem um Vsync novo por `oraculo_servico.VSYNC_PARADO_S` (10 s) depois do primeiro, a rodada para na hora com
  "o jogo parou de emitir Vsync depois de N de Q quadros" (é o jogo, não o oráculo). O pedido largado pelo cliente
  também mata o emulador e solta a vaga.

O pedido vai do MCP ao portão (`/oraculo/<token do job>/<rota>`). O portão confere o token, e o worker põe o item do
job, nunca o que o agente mandou: um job só lê e grava os save states do próprio item. Nenhum pedido muda o estado de
outro, então agentes em paralelo não se atrapalham. O save state nunca sai do oráculo nem do caderno.

Com o Ghidra e o emulador fora, o sandbox do Coder pode encolher, mas os gates, que provam o código com o emulador
deles, não. Para isso, combine `VVBUILDER_PASSOS_DA_MEMORIA=gates,evidence,oracle` (orquestrador e worker: a memória do
item só nos gates) com `VVBUILDER_SANDBOX_LIMITES="code,fix=3g/2"` no worker.

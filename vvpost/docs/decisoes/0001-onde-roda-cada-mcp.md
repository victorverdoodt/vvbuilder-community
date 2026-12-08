# 1. O agente só tem o problema; cada MCP tem um lugar fora dele

**Status:** aceita

**Contexto.** O agente roda sem pedir permissão e lê texto de fora (a issue, o log de produção, o alerta). Até aqui, o
passo inteiro rodava no sandbox do job com a imagem do worker, e a CLI do agente via tudo o que a imagem tem: o código
do worker em `/opt/vvbuilder`, o VVPost compilado e com o fonte em `/opt/vvpost`, o módulo Enterprise, o índice do
código, o REA e o Ghidra. No benchmark de 07/11 um agente chamou o CLI do VVPost direto pelo shell, sem passar pelo MCP:
o que o MCP filtra (a política do agente, a trilha central, as ferramentas do papel do passo) não valia para ele. Cada
MCP novo (Ghidra, visão, navegador, web) repetia a pergunta de onde ele roda e quem enxerga o código dele.

**Decisão.** Quatro lugares, e nenhum MCP no do agente:

| Lugar | O que tem | O que roda |
| --- | --- | --- |
| **agente** | A pasta do job, os runtimes dos projetos (Node, Python, .NET, Postgres, o Chromium) e as CLIs dos agentes | Só a CLI do agente e o que ela roda pelo shell |
| **ferramentas** | O sandbox de sempre, um por job: a imagem do worker, sem segredo nenhum | O passo (`inside.py`), os gates e os MCPs de um por job: VVPost, REA, oráculo (o cliente), código, verificar, navegador, visão, web e o **kit** (as ferramentas de shell da imagem do worker que o agente não tem, como as de binário, disco, emulação e vídeo) |
| **serviço** | O contêiner de vida longa do projeto (o do oráculo, um por projeto na máquina, ou um da máquina para job fora de projeto), sem segredo | O Ghidra e o emulador do oráculo e os MCPs que o núcleo pôs lá, um para N jobs |
| **worker** | As chaves, o token do GitHub, o portão | Git com o token, entrega, release; nenhum MCP |

- **Regra comum para todo MCP.** O catálogo (`worker/vvbuilder_worker/mcps.py`) diz o lugar de cada servidor
  (`lugar`, hoje sempre `ferramentas`) e se ele pode atender N jobs (`compartilhavel`: não lê nada do job). O MCP que
  precisar de um segredo do worker é uma decisão nova, com o lugar novo no catálogo e um registro aqui. O agente alcança qualquer MCP só pela **ponte**
  (`ponte_mcp.py`): a configuração da CLI troca o comando de cada servidor por um cliente genérico de uma linha de
  `node`, que abre uma conexão com o contêiner de ferramentas, manda o token da execução e o nome do servidor e depois
  só copia bytes. O servidor sobe do lado de lá, com o comando e o ambiente do catálogo.
- **O contêiner do agente.** A imagem é a do worker com `-agente` na tag, do alvo `agente` do `worker/Dockerfile`, a
  mesma para todo repositório: nenhuma ferramenta de um projeto entra nela. O passo, no contêiner de ferramentas, pede ao worker que rode a CLI lá
  (`agente_remoto.py`) e recebe a saída linha a linha pelo mesmo protocolo do passo. O contêiner do agente tem as
  mesmas restrições do sandbox (usuário sem privilégio, raiz só leitura, sem capabilities, a rede só do job) e
  reinicia a cada passo.
- **A prova.** Antes de usar uma imagem do agente, o worker roda nela o script que procura o código do worker e do
  VVPost e o comando de cada MCP do catálogo (`agente_remoto.proibidos`); se achar algo, o passo falha com a lista.
  O script sai do catálogo: o MCP novo entra na prova sem ninguém lembrar dele.
- **A topologia é do núcleo, não de um projeto.** Cada servidor aberto pela ponte deixa uma medida (partida, memória,
  chamadas, bytes, duração) no resultado do passo. O núcleo do orquestrador (`nucleo_mcp.py`) decide pelas medidas,
  para qualquer repositório, e cada decisão passa pela escada dele (sombra, guarda, aplicado, com volta sozinha):
  - `mcp:<nome>`: o MCP compartilhável que custa caro a cada execução vai para o **serviço** (um para N jobs); o
    despacho manda `mcp_lugares` e o worker o registra no serviço do projeto (`oraculo.servir`). Quando a medida deixa de
    pedir, ele volta para um por job.
  - `mcp:<nome>@<repo>`: o MCP sem chamada em 90% das execuções de um repositório sai dos passos dele (`mcp_desligados`),
    porque só gasta tokens com o catálogo em cada turno. Depois de 7 dias ele volta, é medido de novo e o núcleo decide
    outra vez. O MCP do VVPost nunca sai.

**Consequências.** O agente não lê o código do worker nem o de nenhum MCP, e não chama o VVPost por fora do MCP. Os
gates e os MCPs continuam onde estavam, com o mesmo código. Cada job passa a ter dois contêineres; a memória do passo
vale para cada um. Enquanto a máquina não tem a imagem do agente (a instalada pelo painel, até o registro publicar as
tags novas), a CLI roda no sandbox como antes e o log do passo diz isso. O teste `worker/tests/test_isolamento.py`
cobre a ponte, o serviço, o kit, a execução no contêiner do agente e a prova da imagem.

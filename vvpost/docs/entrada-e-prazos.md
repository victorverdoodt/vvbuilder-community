## Recurso novo: a regra de entrada e o prazo do que está desligado

### A regra de entrada

Recurso novo na esteira entra assim, ou não entra:

1. **Com a prova do efeito.** Cada recurso traz a métrica que mostra que ele se paga: o braço do benchmark que o
   desliga (`benchmark.RodadaInput.mecanismos`), ou uma medida de `GET /api/metrics`, do diagnóstico ou dos avisos do
   vigia. Sem essa métrica, não há como decidir se ele fica.
2. **Num módulo próprio, com uma chave.** A chave é um mecanismo em `mecanismos.NOMES` ou uma regra da esteira nova
   (`esteira_nova.py`), por projeto ou repositório. Variável de ambiente nova só entra se for de operação, e então
   entra no registro `config.py` (os testes `test_config.py` conferem). Tempo, teto e repetição são constantes.
3. **No teto de tamanho.** Nenhum `.py` passa de 40 KB (o gate `forma` do `vvbuilder.json`). O arquivo que passa
   desse tamanho se divide por fluxo.
4. **Desligado, ou só observando, e com data.** Recurso que entra desligado ganha uma linha na tabela abaixo, com a
   data em que se decide: ligar por padrão ou apagar. O prazo é de 30 dias. Na data, a métrica decide. Sem dado
   suficiente, o prazo anda mais 30 dias uma vez só.
5. **Documentado na página da área.** A página que fala da parte que ele muda (`vvpost/docs/`) explica o recurso. O
   README só muda quando entra uma peça nova.

### O que está desligado ou só observando, e quando se decide

| Recurso | Hoje | Chave | Decide em | O que decide |
| --- | --- | --- | --- | --- |
| Trem de merge | desligado | `trem: true` no projeto | 04/12/2026 | Nos projetos com o trem ligado, as horas de suíte por item entregue contra os projetos sem ele, e quantos lotes caíram na busca binária |
| Adiantar o conflito | ligado | `VVBUILDER_ADIANTAR_CONFLITOS` | 04/12/2026 | No DW3, quantos conflitos o ensaio pegou antes do merge contra quantos voltaram depois do merge |
| A vez por arquivo | ligado | `VVBUILDER_VEZ_POR_ARQUIVO` | 04/12/2026 | Quanto tempo os itens esperaram a vez contra os conflitos que a vez evitou |
| Juntar com os gates | ligado | `VVBUILDER_JUNTAR_COM_GATES` | 04/12/2026 | Quantas vezes os gates do juntado reprovaram o que o merge direto teria deixado entrar |
| Merge pendente | ligado | `projetos.MERGE_PENDENTE_MAX` | 04/12/2026 | Quantos merges pendentes entraram na repetição contra quantos acabaram numa pessoa |
| Resolver o conflito por um job | ligado | `VVBUILDER_PROJETO_RESOLVER_CONFLITO` | 04/12/2026 | Quantos jobs de conflito terminaram com o PR dentro, e quanto custaram |
| Condutor | desligado (`observar` no compose) | `VVBUILDER_CONDUTOR` | 04/12/2026 | As decisões que ele registrou observando, comparadas com o que de fato aconteceu depois |
| Autoajuste | desligado (`observar` no compose) | `VVBUILDER_AUTOAJUSTE` | 04/12/2026 | Se as propostas que ele aprovou na prova ganharam no treino. Os 9 casos dão pouca amostra, e o placar externo (A0) resolve isso |
| Ajuste dos CPUs | observando | `VVBUILDER_AJUSTE` | 04/12/2026 | Se as recomendações dele cortariam a espera por vaga sem passos acima do p90 |
| Condutância do roteador | observando | `condutancia.py` | 04/12/2026 | Se a escolha pela condutância teria custado menos por item entregue que a escolha fixa |
| MCP `codigo` | desligado | mecanismo `codigo` | quando o placar externo (A0) rodar | O braço `{"codigo": true, "mapa": false}` contra a rodada com o mapa, no custo por tarefa resolvida |
| MCP `verificar` | desligado | mecanismo `verificar` | quando o A0 rodar | Menos rodadas do Fixer por item, que paguem os testes a mais no passo |
| Contexto exato da falha | desligado | mecanismo `contexto` | quando o A0 rodar | Menos leituras de arquivo e menos rodadas do Fixer |
| MCP `navegador` | desligado | mecanismo `navegador` | quando o A0 rodar | Os itens de tela que passam na primeira revisão visual |
| Sessão nova do Fixer | ligado (06/11, pelo benchmark sintético) | mecanismo `compactar` | 06/12/2026 | O custo real dos fix longos com ele, sem mais rodadas do Fixer por item, contra o que o sintético previu |
| Fixer retomado só com o novo | ligado (07/11, pelos cortes de leitura) | mecanismo `fix_delta` | 07/12/2026 | Tokens de entrada por fix retomado e rodadas do Fixer por item, contra os fix retomados antes dele, sem subir os fix que repetem uma tentativa já feita |
| Cobertura da issue | desligado | mecanismo `cobertura` | 06/12/2026 | Nos repositórios com ela ligada, quantos planos citaram um nome da seção (criar, outro nome ou `Decisão:`) e quantos jobs voltaram da revisão humana por pedido entendido errado, contra os sem ela |
| Filtro de saída das ferramentas | desligado | mecanismo `filtro_saida` | 06/12/2026 | A campanha token-eficiente (`POST /api/esteira/token-eficiente`): tokens por acerto do braço `filtro_saida` contra a base, sem perder taxa de acerto nem subir as correções |
| Ferramentas por evidência | desligado | mecanismo `ferramentas_evidencia` | 06/12/2026 | A mesma campanha: tokens por acerto do braço `ferramentas_evidencia` contra a base, sem perder taxa de acerto |
| Índice próprio do projeto | desligado | mecanismo `indice` | 06/12/2026 | O replay (`GET /api/esteira/indice`): recall@10 do índice acima do do prompt de hoje; e o braço `indice` da campanha: turnos e tokens por acerto contra a base, com acerto igual |
| MCP do VVPost enxuto | desligado | mecanismo `mcp_enxuto` | 06/12/2026 | O braço `mcp_enxuto` da campanha: tokens por acerto contra a base, com acerto igual e sem subir os turnos (o `describe_tool` custa um turno a mais quando a ferramenta é nova) |
| Passagem literal ao Fixer | desligado | mecanismo `passagem_literal` | 25/12/2026 | O braço `passagem_literal` da campanha: rodadas do Fixer por item e acerto contra a base, que paguem os tokens a mais das trocas literais (até 64 mil caracteres) |
| Canal dos agentes | desligado | mecanismo `canal` | 25/01/2027 | Ligado no DW3 primeiro: perguntas e achados respondidos no canal que poupem rodadas do Fixer, e anexos que o próximo passo de fato abre, sem custo de tokens maior que o ganho |
| Gate curto no Stop do Coder (Claude Code) | desligado | mecanismo `gate_stop` | 15/02/2027 | O braço `gate_stop`: rodadas do Fixer por item e US$ por item entregue contra a base, sem perder acerto; o receituário sintético (`gate_no_turno`) dá o prior |
| Guarda pelo PreToolUse (Claude Code) | desligado | mecanismo `guarda_gancho` | 15/02/2027 | O braço `guarda_gancho` contra a guarda de hoje (parar e retomar): turnos e tokens de entrada depois da espiral, e o acerto do item |
| Catálogo grande de MCP enxuto na ponte | ligado (08/11, pelos tokens do DW3: o REA pôs ~75 mil tokens de catálogo em cada turno, sem chamada) | `enxuto_mcp.LIMITE_BYTES` | 08/12/2026 | Tokens de entrada por execução nos passos com o REA, contra os de 07/11 depois do #320, sem cair a fração das execuções que chamam o REA; e quantas vezes o `descrever_ferramenta` foi usado (`enxuto` em `mcps_medidos`) |
| Leitura da web pelo portão | desligado | mecanismo `web` | 06/12/2026 | O braço `web` da campanha: acerto e tokens por acerto contra a base, e nenhuma leitura recusada por segredo na URL nos jobs com ele |
| MCP `midia` (medir e recortar vídeo e áudio) | desligado | mecanismo `midia` | quando o primeiro desafio de entrega de mídia (vvbuilder-video) rodar | Os itens de mídia que passam na primeira revisão com o agente medindo o vídeo (duração, pretos, congelados, loudness) em vez de entregar às cegas, e o custo do passo com a camada kit-video |
| MCP `audio` (voz e música pelo portão) | desligado | mecanismo `audio` | quando o primeiro desafio de entrega de mídia (vvbuilder-video) rodar | O custo em caracteres e faixas por entrega (execução `audio` do passo) contra o teto de 40 chamadas por passo, e a narração gerada aceita na revisão sem regravar |

O modo de investigação (mecanismo `investigacao`) fica de fora da tabela. Ele é desligado de propósito, para tarefa
difícil, e quem cria o job escolhe.

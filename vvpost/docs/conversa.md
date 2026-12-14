## Conversa com o agente

A conversa do painel (`orchestrator/app/conversa_painel.py`; no VVPost, **Conversar** no balão) é um job sem o grafo:
cada mensagem da pessoa vira o passo `conversa` (`turno-N`), com o roteador, o teto de gasto, o sandbox e a trilha de
sempre, e cada turno continua a sessão da CLI do anterior. No modo leitura o que o agente muda é desfeito no fim do
turno; no modo edição fica na pasta da conversa. Nada vira commit: o código sai pelo **Virar job**, e os gates e o
Revisor rodam dentro da conversa sob pedido (ver o Revisor).

**Várias conversas ao mesmo tempo.** Cada conversa tem a pasta do job dela, inclusive no mesmo repositório. Quantos
turnos respondem juntos é a regra `conversas_em_paralelo` do painel (padrão 3, de 1 a 20), que vale no próximo turno sem
reiniciar nada:

```bash
curl -fsS -X PUT -H 'Content-Type: application/json' http://localhost:8090/api/settings -d '{"conversas_em_paralelo": 5}'
```

O orquestrador não entrega mais turnos que isso somando as máquinas, e cada worker recebe o número no heartbeat e ajusta
as vagas da faixa `conversa` (`worker/vvbuilder_worker/vagas_conversa.py`): subir abre vagas na hora, baixar deixa as
de sobra paradas (a que está num turno termina). Antes do primeiro heartbeat valem as do `WORKER_LANES`
(`conversa*3=conversa`). As vagas além da primeira só pegam um turno quando a CPU e a memória comportam, como nas outras
faixas. Com a CLI no login da própria máquina (o plano pessoal, sem chave), valem também as duas vagas por conta
desse login (`login_cli.PARALELO`): o terceiro turno espera um dos outros terminar, e o log do worker diz que ele espera
a vaga. A conversa que espera a pessoa aprovar uma ferramenta não conta: o pedido aberto cede a vaga até a decisão, e a
CLI só segue quando pega uma de novo.

**Anexos.** A pessoa manda imagem (PNG, JPEG, GIF), vídeo (MP4, WebM), log ou texto (`.txt`, `.log`, `.md`, `.json`,
`.csv`, `.yaml`, `.xml`, `.sql`, `.har`) junto da mensagem, até 10 por mensagem (`orchestrator/app/conversa_anexos.py`):

```bash
curl -fsS -X POST --data-binary @tela.png "http://localhost:8090/api/conversas/anexos?nome=tela.png"   # devolve o sha256
curl -fsS -X POST -H 'Content-Type: application/json' http://localhost:8090/api/conversas/12/mensagens \
  -d '{"texto": "O botão some nesta tela", "anexos": ["<sha256>"]}'
```

Quem só manda texto (o plugin do VVPost, que anexa pelo clipe do balão) sobe o arquivo em base64 com `base64=true`.
Os bytes ficam com os anexos do canal do job (o bucket do VVCloud ou o volume do orquestrador), e uma nota da pessoa no
canal da conversa cita os mesmos sha256, o que vale a retenção de 90 dias. O worker baixa os anexos antes do turno e
os põe em `.vvbuilder-anexos/turno-N/<nome>` na pasta da conversa, fora do Git: não entram no diff, no checkpoint nem
no Virar job. O agente lê o caminho junto da mensagem; a conversa que muda de máquina baixa de novo os de todos os
turnos.

**Aprovar cada ferramenta.** Aberta com `"aprovar_ferramentas": true` (no VVPost, **Conversar aprovando cada
ferramenta**), a conversa pergunta antes de cada comando e de cada mudança de arquivo, e o turno espera a pessoa
(`orchestrator/app/conversa_permissoes.py`, `worker/vvbuilder_worker/permissao.py`):

- No Claude Code, um gancho `PreToolUse` (passado em `--settings`) para `Bash`, `Edit`, `Write`, `MultiEdit`,
  `NotebookEdit` e `WebFetch`; leitura, busca e os MCPs não perguntam (os do VVPost seguem a política do agente). Nas
  CLIs ACP, o `session/request_permission` do protocolo, menos o que a CLI marca como leitura, busca ou raciocínio.
- Codex, Gemini e OpenCode não dão um ponto de pergunta por ferramenta sem tela: com a opção ligada, o turno falha
  com o motivo, em vez de rodar sem a pessoa ver.
- O pedido sai pelo portão do worker (a rota `/canal` do job) e aparece em `permissoes` no `GET /api/conversas/{id}`,
  com a ferramenta e o comando ou o arquivo com o trecho. `POST /api/conversas/{id}/permissoes/{pid}` com
  `{"aprovar": true|false, "sempre": false, "motivo": ""}` decide; `sempre` vale para a ferramenta até o fim da
  conversa. O webhook de "espera você", quando configurado, avisa cada pedido (tipo `ferramenta`).
- **Liberar tudo** (no VVPost, o botão no balão da conversa; na CLI e no MCP, `vvbuilder conversas liberar <id>` e
  `vvbuilder_conversas_liberar`): `POST /api/conversas/{id}/liberar` tira a aprovação da conversa até o fim. O que
  espera a pessoa é aprovado na hora, cada pedido novo do turno em curso volta aprovado, e os turnos seguintes rodam
  sem a pergunta, como uma conversa aberta sem ela.
- Sem resposta em 30 minutos, no fim do turno, sem o sandbox (o portão) ou com erro, a ferramenta é negada: na dúvida,
  nada muda. O agente é avisado no prompt de que cada mudança espera a pessoa e de que a negação não se contorna.

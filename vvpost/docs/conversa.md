## Conversa com o agente

A conversa do painel (`orchestrator/app/conversa_painel.py`; no VVPost, **Conversar** no balão) é um job sem o grafo:
cada mensagem da pessoa vira o passo `conversa` (`turno-N`), com o roteador, o teto de gasto, o sandbox e a trilha de
sempre, e cada turno continua a sessão da CLI do anterior. No modo leitura o que o agente muda é desfeito no fim do
turno; no modo edição fica na pasta da conversa. Nada vira commit: o código sai pelo **Virar job**, e os gates e o
Revisor rodam dentro da conversa sob pedido (ver o Revisor).

**Várias conversas ao mesmo tempo.** Cada conversa tem a pasta do job dela, inclusive no mesmo repositório, e a faixa
`conversa` do worker tem três vagas (`WORKER_LANES`, `conversa*3=conversa`): até três turnos respondem juntos na mesma
máquina, e as vagas além da primeira só pegam um turno quando a CPU e a memória comportam, como nas outras faixas.

**Anexos.** A pessoa manda imagem (PNG, JPEG, GIF), vídeo (MP4, WebM), log ou texto (`.txt`, `.log`, `.md`, `.json`,
`.csv`, `.yaml`, `.xml`, `.sql`, `.har`) junto da mensagem, até 10 por mensagem (`orchestrator/app/conversa_anexos.py`):

```bash
curl -fsS -X POST --data-binary @tela.png "http://localhost:8090/api/conversas/anexos?nome=tela.png"   # devolve o sha256
curl -fsS -X POST -H 'Content-Type: application/json' http://localhost:8090/api/conversas/12/mensagens \
  -d '{"texto": "O botão some nesta tela", "anexos": ["<sha256>"]}'
```

Os bytes ficam com os anexos do canal do job (o bucket do VVCloud ou o volume do orquestrador), e uma nota da pessoa no
canal da conversa cita os mesmos sha256, o que vale a retenção de 90 dias. O worker baixa os anexos antes do turno e
os põe em `.vvbuilder-anexos/turno-N/<nome>` na pasta da conversa, fora do Git: não entram no diff, no checkpoint nem
no Virar job. O agente lê o caminho junto da mensagem; a conversa que muda de máquina baixa de novo os de todos os
turnos.

## Escolher o modelo pela tarefa: o agente Automático

Com o agente **Automático** (`auto`, no painel, nas regras ou na esteira), o roteador (`orchestrator/app/roteador.py`)
escolhe a CLI e o modelo de cada passo: tarefa simples vai para um modelo barato, complexa para um forte, e a correção
que não sai sobe de nível. Escolher não custa chamada de modelo.

| Passo | Nível |
| --- | --- |
| Planner | `media`; o plano termina com `Complexidade: simples \| média \| complexa` |
| Coder | etiqueta do ticket ou marcador na issue (`vvbuilder:simples`, `vvbuilder:media`, `vvbuilder:complexa`), senão `complexa` num conflito de merge, senão a linha do Planner, senão o texto da issue (segurança, migração, auth, concorrência, vários serviços puxam para cima; texto, rótulo, renomear, numa issue curta, puxam para baixo), e `media` na dúvida |
| Fixer | o do Coder; tarefa `simples` que falhou nos gates sobe um nível já na 1ª correção, e da 2ª em diante cada rodada sobe um, até o teto (`maxima`) |
| Revisor | os candidatos do Revisor (`claude-code:claude-sonnet-5-5`, `opencode:deepseek/deepseek-v4-pro`, `opencode:opencode-go/deepseek-v4-pro`), depois `media`, de preferência numa CLI diferente da que escreveu o código e, sem outra, noutro modelo. Vale também no job de projeto sem `modelo_revisor` |
| Análise de sinal do VVCloud | `complexa` |

| Nível | Candidatos padrão, em ordem |
| --- | --- |
| `simples` | `opencode:opencode-go/deepseek-v4.1-flash`, `opencode:deepseek/deepseek-flash`, `claude-code:claude-haiku-5-5` |
| `media` | `opencode:opencode-go/deepseek-v4-pro`, `opencode:deepseek/deepseek-v4-pro`, `claude-code:claude-sonnet-5-5` |
| `complexa` | `claude-code:claude-opus-5-5` |
| `maxima` | `claude-code:claude-fable-5-1` (só pela escalada) |

O DeepSeek escreve e o Sonnet revisa: no DW3 (102 jobs de item, 31/10 a 04/11) o Sonnet custou US$ 6,54 por item
entregue no Coder, contra US$ 0,87 a 0,95 do DeepSeek, sem entregar mais; no Revisor, o DeepSeek deixou passar 6
aprovações erradas e o Sonnet nenhuma. Sem saldo na conta do Claude, o Revisor cai no v4-pro.

Fallback: candidato cuja CLI não está pronta no worker do job, ou, no OpenCode, cujo provedor não tem chave (o worker
diz o nome das chaves que tem, nunca o valor) ou cujo modelo não está na lista de `opencode models` do worker, fica de
fora; sem ninguém no nível, vale o de cima até o teto e depois o de baixo. Quando a cota acaba ou a chave é recusada, o
worker falha o passo com `provedor: ...` e o passo roda de novo no próximo candidato (`<passo>-r2`, até
`graph.ROTEADOR_TENTATIVAS`, padrão 3); a conta recusada (a chave da CLI, ou o provedor no OpenCode) fica de fora do
resto do job. Quando a CLI sai sem fazer nada porque não conhece o modelo (o OpenCode só diz "Unexpected server error"),
o worker falha com `provedor: ... recusou o modelo` e só aquele modelo sai do job; vale também para o Revisor. O Fixer só continua a sessão da rodada anterior quando a CLI
é a mesma. Cada escolha fica no job (`result.rotas`: CLI, modelo, nível e motivo), na trilha e no Resumo da execução.

Os níveis e o teto mudam nas regras do painel (Agentes e regras, ou `PUT /api/settings` com
`{"roteador": {"niveis": {"simples": ["opencode:deepseek/deepseek-flash"]}, "teto": "complexa", "revisor": ["opencode:deepseek/deepseek-v4-pro"]}}`;
o nível que não vem segue o padrão, e `"revisor": []` deixa o Revisor só com o nível médio) e, por repositório, num agente da esteira com `cli: auto`:

```yaml
agentes:
  economico:
    cli: auto
    niveis:
      simples: [opencode:deepseek/deepseek-flash]
      complexa: [claude-code:claude-opus-5-5, opencode:deepseek/deepseek-v4-pro]
    teto: complexa
```

**Uma CLI por etapa: dificuldade, definição fixa ou cota.** A dificuldade é um dos modos. Em `etapas`, cada etapa
(`plan`, `spec`, `code`, `fix`, `critique`, `conversa`, `analyze`; a etapa é o começo da chave do passo, `fix-3` é `fix`)
escolhe o seu:

| Modo | Como escolhe |
| --- | --- |
| `dificuldade` | os níveis acima (o padrão de toda etapa que não aparece) |
| `fixo` | os candidatos da etapa, na ordem; nenhum pronto, cai nos níveis e a trilha diz "nada pronto em etapas.<etapa>" |
| `cota` | os mesmos candidatos, o que tem mais folga no plano primeiro: a janela mais cheia de cada provedor que ainda não voltou (5 h e 7 dias do Claude, as do Codex, o saldo), lida pelo worker em `limites.py`; sem leitura conta como 50% |

```yaml
agentes:
  misto:
    cli: auto
    etapas:
      plan: codex:gpt-5                 # atalho do modo fixo
      spec: { modo: fixo, candidatos: [claude-code:claude-haiku-5-5] }
      code: { modo: dificuldade }
      fix: { modo: cota, candidatos: [claude-code:claude-opus-5-5, codex:gpt-5] }
      critique: { modo: fixo, candidatos: [gemini] }
```

O mesmo vai nas regras do painel (`{"roteador": {"etapas": {...}}}`). Nos modos `fixo` e `cota`, o Revisor usa a lista da
etapa no lugar dos candidatos do Revisor e não prefere outra CLI (ele ainda evita o mesmo `cli:modelo` que escreveu o
código); a recusa do provedor no meio do passo troca de candidato dentro da lista. A conversa que responde uma pergunta
do canal do job (`canal_perguntar` e `canal_delegar`) roda na etapa do papel perguntado: `planner` em `plan`, `coder`
em `code`, `fixer` em `fix` e `revisor` em `critique`. A rota
gravada ganha `modo` e `etapa`, e a trilha diz, por exemplo, "fix-1: o roteador escolheu codex com gpt-5 (etapa fix, modo
cota (janela do plano em 22%))". Vale só no job `auto`: benchmark e projeto com modelo fixo não mudam.

**Esforço por candidato, etapa e nível.** O candidato pode levar o esforço no fim (`cli:modelo@conta#esforço`, com
`low`, `medium`, `high`, `xhigh` ou `max`), nos níveis, no Revisor, nas etapas e nas regras, inclusive no agente da esteira
com `cli: auto`. Nas regras do painel, `esforco` dá o padrão por etapa ou por nível
(`{"roteador": {"esforco": {"plan": "high", "critique": "high", "simples": "low"}}}`): vale o do candidato, depois o da
etapa, depois o do nível em que o candidato foi achado. O esforço vai ao worker como o da frente (`job.esforco`): o
`--effort` do Claude Code e o `model_reasoning_effort` do Codex; as outras CLIs ignoram. A trilha diz "o roteador
escolheu claude-code com claude-sonnet-5-5, esforço high (...)", e o override da frente passa por cima. Assim dá para
medir, por exemplo, Planner e Revisor num modelo médio com esforço alto contra um modelo forte com esforço baixo.

**Regras: uma lista só para escolher conta e modelo.** `regras` (`orchestrator/app/regras.py`) junta o que antes
pedia formatos diferentes: cada regra diz quando vale (`quando`), o que usar (`usar`) e como escolher (`como`), e a
**primeira regra que casa** com o passo põe os candidatos dela antes dos níveis. Uma regra só com `nunca` não escolhe:
tira os candidatos que casam com o padrão de tudo o que vem depois, inclusive dos níveis.

| Campo | Valores |
| --- | --- |
| `quando` | `etapa`, `nivel` (o que o roteador deu ao passo), `rodada` (a partir de qual rodada do Fixer), `repo`, `cliente`, `projeto`, `tipo` (o `kind` do ticket), `etiqueta`; uma lista casa com qualquer valor; vazio casa sempre |
| `usar` | `cli:modelo` (com peso depois do espaço, para `como: peso`), `grupo:<nome>` e `dificuldade` (os níveis). Sem `dificuldade`, nada pronto na lista cai nos níveis, como o modo fixo, a não ser com `senao: parar` |
| `como` | `ordem` (o padrão), `folga` (mais folga na janela do plano, como o modo cota), `peso` (sorteio pelos pesos, estável no mesmo job e passo), `rodizio` (cada job começa num candidato) e `barato` (pela tabela de preços; sem preço, no fim) |
| `evitar` | `mesma-cli-do-coder` e `mesma-conta-do-coder`: vão para o fim e só valem sem outro pronto |
| `nunca` | padrões `cli:modelo` com `*` (`claude-code:*`, `*:claude-opus-*`, `opencode:deepseek/*`) |

```yaml
agentes:
  livre:
    cli: auto
    grupos:
      fortes: [claude-code:claude-opus-5-5, codex:gpt-5]
    regras:
      - { nome: Cliente Acme sem Claude, quando: { cliente: acme }, nunca: ["claude-code:*"] }
      - { nome: Correção que não anda, quando: { etapa: fix, rodada: 3 }, usar: [grupo:fortes], como: rodizio }
      - { nome: Simples meio a meio, quando: { etapa: [code, fix], nivel: simples },
          usar: ["opencode:opencode-go/deepseek-v4.1-flash 50", "opencode:deepseek/deepseek-flash 50"], como: peso }
      - { nome: Revisor de outra CLI, quando: { etapa: critique }, usar: [claude-code:claude-sonnet-5-5, codex:gpt-5],
          evitar: [mesma-cli-do-coder] }
```

O mesmo vai nas regras do painel (`{"roteador": {"regras": [...], "grupos": {...}}}`); a camada de cima (a esteira, o
benchmark) vem antes na lista. As `etapas` continuam valendo e viram regras no fim da lista, com a rota de antes (nível
`etapa` e o `modo`). A rota de uma regra nova grava o nível `regra` e o nome dela, e a trilha diz "regra Simples meio a
meio, peso". Para ver antes o que seria escolhido, `POST /api/regras/simular` com `{repo, etapa, nivel, chave}` (e
`regras`/`grupos` para testar uma lista antes de gravar) devolve a rota e, para cada regra, se casou e por quê, com os
workers e as cotas de agora, sem gravar nada.

**Contas e cotas da pessoa.** `GET /api/contas` (`orchestrator/app/contas.py`) lista as contas: sem nada cadastrado,
uma por CLI com login e uma por chave presente nos workers (o id é o provedor da cota: `claude-code`, `codex`,
`deepseek`, `opencode-go`...), com as cadastradas por cima pelo id (`PUT /api/contas` com `contas`: `id`, `tipo`
`login`/`chave`/`gratis`, `cli`, `provedor`, `chave` com o nome da variável e nunca o valor, `paralelo`, `etiquetas`).
**Várias contas da mesma CLI.** O worker declara as pastas de login a mais em `WORKER_LOGIN_CONTAS`
(`trabalho=claude-code:.vvbuilder/contas/trabalho,codex-2=codex:/srv/codex-2`, a pasta relativa ao `WORKER_LOGIN_HOME`
ou absoluta; faça o login da CLI uma vez com `CLAUDE_CONFIG_DIR` ou `CODEX_HOME` apontando para ela). Cada uma vira a
conta `claude-code@trabalho` na lista e no heartbeat do worker. Na regra (ou no nível), o candidato pede a conta no fim:
`claude-code:claude-opus-5-5@trabalho`. Ele só vale no worker que tem a pasta; o passo roda a CLI com a pasta dela montada
em `/vvbuilder-contas/<id>` no sandbox, com vagas próprias (o `paralelo` do login é por conta), e a cota recusada dessa
conta não tira a conta padrão nem as outras. O rodízio entre assinaturas do mesmo fornecedor é livre (`como: rodizio`
com as contas no `usar`). Na revisão, a conta é a do revisor. A conta também pode ter a
própria chave de API no cofre: veja [Chave por conta e por cliente](agentes.md#chave-por-conta-e-por-cliente).

As cotas da pessoa limitam o quanto a esteira usa de cada conta, além do limite do próprio provedor:

```json
{"cotas": [
  {"conta": "claude-code", "janela": "7d", "ate": "60%"},
  {"conta": "deepseek", "janela": "mes", "ate": "30 usd", "ao_bater": "parar"},
  {"conta": "*", "janela": "dia", "ate": "200 passos"}
]}
```

`ate` em `%` usa a janela que o provedor informa (`janela: plano` é a mais cheia); em `usd`, `tokens` ou `passos`, o
uso dos passos da conta em `agent_runs` na janela (`5h`, `dia`, `7d`, `semana`, `mes`). `60%` é a reserva para uso
manual: a esteira para em 60% e deixa o resto para a pessoa. Bateu: com `ao_bater: pular` (o padrão) a conta vai para o
fim da lista e só roda sem outro candidato pronto; com `parar` ela fica de fora. A trilha diz por quê ("cota de
claude-code: 61% de 60% na janela 7d"), e o `GET` devolve, por conta, as cotas com o uso de agora e `bateu`.

No benchmark, `auto` é mais um agente da rodada: o roteador contra cada modelo fixo, nos mesmos casos.

**Condutância das rotas (modo sombra).** `GET /api/roteador/condutancia` (`orchestrator/app/condutancia.py`, aba *Rotas
do roteador* da mesa dos alvos, na Esteira com a lente núcleo) mede, por passo e nível (`code/simples`, `plan/media`, `fix/complexa`, `critique/media`), quanto cada candidato entrega e custa, e qual um roteador
adaptativo (Thompson Sampling com decaimento) escolheria. Não muda nenhuma escolha. Entram os jobs roteados (`auto`, a
rota gravada, peso 1), os de modelo fixo (o modelo de cada passo pelo `agent_runs`, no nível que o roteador teria dado,
peso 0,5; o modelo que não é candidato desse nível entra no mais perto em que é, e o que não é candidato de nenhum
aparece em `fora_dos_candidatos`) e o benchmark; cada braço mostra a quebra `roteado`, `fixo` e `benchmark`. A escolha
do adaptativo sem nenhuma amostra do escolhido vem como `pelo_prior` (exploração), não como troca. O Coder responde pelo job inteiro
(o Planner e o Revisor levam o mesmo resultado; a correção vale 1 se o job foi entregue):
entregue de primeira vale 1, entregue depois de correção ou retomada 0,5, recusado ou parado nos gates 0 (falha de passo
e cancelamento não contam); no benchmark, acertou 1, barrada 0,5, não corrigiu 0 e entrega errada 0 com peso 2, e o caso
com modelo fixo entra em todo nível em que o modelo é candidato. Cada resultado perde metade do peso a cada 30 dias; sem
dado, o primeiro da lista começa na frente (Beta(3, 1) contra Beta(1, 1)); nota = entrega − 0,2 × custo do job ÷ US$ 0,50.
O contexto diz `trocaria` quando outro candidato passou o primeiro da lista e `explora` no que receberia o piso de 10%.

**Escolha de uma frente só (override).** `POST /api/jobs/{id}/override` com `{ agent?, model?, esforco? }`
(`orchestrator/app/override.py`) grava em `ticket.override` a CLI, o modelo e o esforço (`low`, `medium`, `high`,
`xhigh`, `max`) que a pessoa ou a central escolheu no seletor do chat daquela execução ou conversa. Vale por cima das
regras a partir do próximo passo, só nela, e o evento do job diz a troca; o Revisor (`critique`) segue as regras, para
revisar com outro olhar. Trocar a CLI sem dizer o modelo usa o padrão dela, e a conta da rota sai. Tudo vazio volta para
as regras. O esforço vai ao worker no job do passo e vira o `--effort` do Claude Code e o `model_reasoning_effort` do
Codex (`max` vira `xhigh`); as outras CLIs ignoram.

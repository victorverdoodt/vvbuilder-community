## Revisor independente

Depois dos gates e das evidências, outro agente revisa a mudança numa sessão nova (`orchestrator/app/prompts/critique.md`):
recebe a issue, o plano e o diff (até `graph.CRITIQUE_DIFF_MAX` caracteres; o resto ele lê no repositório) e
responde com o veredito e os achados (`bloqueante`, `importante`, `menor`, com categoria, arquivo, linha e `confianca` de
0 a 1). O prompt cobre sete categorias, e problema real e pequeno entra como `menor` em vez de ficar de fora.
O que ele mexer no repositório é desfeito: o diff entregue é só o do implementador.

- **Duas passadas** (`graph.REVISOR_PASSADAS`, 2): a primeira sessão fica só no que bloqueia o merge (issue,
  defeito, segurança, confiabilidade); a segunda, com a lista da primeira, nas categorias de qualidade (API e
  arquitetura, testes, manutenção, documentação, acessibilidade) e nos menores. Achado da segunda no mesmo arquivo e a
  até 3 linhas de um da primeira sai como repetido; o veredito é `mudar` se qualquer uma pedir. Com 1, a passada única
  de antes. Foi o que mediu melhor no ReviewBench (`reviewbench/README.md`): no prompt amplo numa passada só, o recall
  dos problemas graves caiu de 64 para 45%; dividido, voltou a 66% sem perder o resto.
- **Passadas por repositório e por projeto**: `revisor_passadas` (`1`, `2` ou `auto`) na etapa `desenvolver` do
  `esteira.yaml`, ou no projeto (`POST /api/projetos` e `PATCH /api/projetos/{id}`), passa por cima do padrão. Em
  `auto`, que é o padrão dos jobs de projeto, o worker faz uma passada só quando o diff tem menos de 300 linhas e de 8
  arquivos (`graph.REVISOR_AUTO` e `_ARQUIVOS`) e não mexe em gate, workflow ou infraestrutura (Dockerfile,
  compose, `.tf`, `infra/`, `deploy/`, `k8s/`, `helm/`). A verificação de segurança continua, só nos achados de
  segurança. Fora de projeto e sem a regra, nada muda.
- **Revisor leve**: quando o `auto` escolhe uma passada (diff pequeno) e na resolução de conflito de um item de projeto,
  o Revisor só lê os arquivos do diff (no Claude Code, `Read` e `Grep`; no OpenCode, sem shell nem busca), fica no que
  impede o merge e tem até `graph.REVISOR_LEVE_TURNOS` (12) turnos, sem continuação. Se não couber, cai para a
  revisão inteira no mesmo passo. `graph.REVISOR_LEVE` desliga.
- **Verificação de segurança** (`graph.REVISOR_VERIFICAR_SEGURANCA`, padrão 1): cada achado tem `categoria`, e uma
  sessão curta confere os de `seguranca` seguindo a entrada até o uso. O que ela rejeita vira `menor`, marcado em
  `rebaixado` com o motivo: não bloqueia nem pesa no score, mas continua no PR (num prontuário, um achado de segurança
  verdadeiro não pode sumir). No ReviewBench, a precisão de segurança foi de 20 para 50%.
- **Bloqueante verificado** (esteira nova `verificar_bloqueantes`, por projeto): a mesma sessão curta confere também
  todo bloqueante, de qualquer categoria, com um modelo barato: o irmão barato do modelo do Revisor
  (`grafo_revisao.BARATO_DE`: o v4-pro confere com o v4-flash, o Sonnet e o Opus com o Haiku), a regra `verificador`
  (`{"agent", "model"}`) ou, sem os dois, o próprio Revisor. O que ela não confirma vira `importante`, marcado em
  `rebaixado`; o confirmado leva `verificado: true`. A linha da revisão em `result.revisoes` conta os verificados e os
  rejeitados. Um bloqueante falso custa uma rodada do Fixer (~US$ 0,43 e 10 a 40 min no DW3).
- **Teto de rodadas** (esteira nova `teto_revisor`): a 3ª revisão com bloqueante no job (fora as que rodam junto com os
  gates) não vai direto a outro fix. O job fica aguardando a nota do gerente (`espera_nota.py`, uma vez por job), que
  decide entre voltar ao plano, dividir o item, aceitar o achado ou mandar seguir. As duas mudanças vêm do post de code
  review do time do Claude Code, em que a média de revisões até passar caiu de 2,08 para 1,32 e os PRs com 5 ou mais
  rodadas caíram de 8,9 para 1,5%.
- **Seguimento e classe**: cada achado traz `classe` (o tipo do problema em poucas palavras, como "nulo" ou "corrida").
  Da segunda revisão em diante, a linha dela em `result.revisoes` traz `seguimento`: quantos bloqueantes da anterior o
  Fixer resolveu e quantos persistiram (reabertos, ou o mesmo arquivo a até 3 linhas), com as classes. É a medida para
  calibrar a verificação e a confiança no ReviewBench.
- **O que entra**: só o que a mudança introduziu ou expôs; para dizer que quebra outra parte do código, o achado aponta
  essa parte; achado sustentado por uma regra do `AGENTS.md`/`CLAUDE.md` cita a regra. Bloqueante com confiança abaixo
  de `graph.CONFIANCA_BLOQUEIO` (padrão 0,7) conta como importante, e o achado diz que foi rebaixado.
- **Teste sem sinal** (a checagem test-signal do t3code, MIT): entre os testes que a mudança acrescenta ou aumenta, o
  Revisor aponta o que só incha a suíte (o que o tipo já garante, texto ou constante, espelho do mock, caso novo onde
  bastava uma linha na tabela vizinha, o mesmo caso em outra camada), com uma correção só e pedindo menos, nunca mais.
  A classe "teste sem sinal" é sempre "menor" (`normalizar_achados` rebaixa o que vier acima): não volta ao Fixer nem
  tira a aprovação automática, e aparece no PR.
- **Guia de revisão** (`guia_revisao.LIGADO`, a ideia dos review guides do t3code, MIT): quando o Revisor aprova, uma
  sessão curta, só de leitura, com o mesmo modelo barato do bloqueante verificado (`grafo_revisao.verificador`), escreve
  um passeio pela mudança para quem decide o merge: de 1 a 8 paradas na ordem de leitura (o contrato ou o dado, o que o
  implementa, quem chama e a tela), cada uma com título, antes e depois, até 3 trechos do diff e, só onde há uma decisão,
  um "olhe com atenção" (troca, contrato, produto, risco ou acessibilidade). O worker (`worker/vvbuilder_worker/guia.py`)
  confere a resposta contra o diff do item inteiro: o trecho fora de um hunk sai, o código vem do arquivo, e o arquivo
  mudado que nenhuma parada cita vai para uma parada final. Fica em `result.critique.guia`, na aba **Guia** da execução e
  num bloco recolhido no corpo do PR (sem o código quando passa de `guia_revisao.PR_MAX` caracteres). Não procura
  defeito, e sem resposta o job segue sem guia.
- **Formato**: a resposta final vai com o JSON Schema do passo (`worker/vvbuilder_worker/esquemas.py`), que o Claude
  Code recebe em `--json-schema` e o Codex em `--output-schema`; as outras CLIs seguem o formato pelo prompt. A análise
  de sinal do VVCloud usa o mesmo caminho.

- **Qual agente**: a regra `reviewer_agent` (painel, Regras). Em `auto` (padrão), uma CLI pronta nos workers diferente
  da que escreveu o código (Claude Code, Codex, Gemini ou OpenCode, nessa ordem); sem outra pronta, a mesma CLI numa
  sessão nova, e o painel diz isso. Uma CLI escolhida vale para todos os jobs; `off` desliga. Por repositório, `revisor`
  na etapa `desenvolver` do `esteira.yaml` (um nome de `agentes`, com o modelo dele, a CLI, `auto` ou `off`) passa por
  cima da regra. Job de projeto revisa com o agente e o modelo do projeto, numa sessão nova.
- **Bloqueante** volta para o Fixer com os achados como falha (conta como rodada de correção), os gates rodam de novo
  e o Revisor revisa a nova rodada. Sem rodada sobrando, o job vai para a revisão humana (sem aprovação automática) e o
  score perde 25. Cada achado importante tira 5 (até 15).
- **Revisor que não roda** (CLI ausente, resposta fora do formato) não derruba o job: ele segue sem aprovação
  automática e o score perde 10.
- Os achados aparecem no Resumo da execução, nos eventos e no corpo do PR. O Revisor gasta como os outros agentes:
  entra no teto de gasto e de turnos.
- **Fora da esteira**: `reviewbench/` empacota o Revisor como agente do ReviewBench, o benchmark aberto de revisão
  de código do GitHub, para medir o recall dele em PRs reais.

### Gates e Revisor dentro da conversa

A conversa em modo edição muda a pasta de turno em turno, e a pessoa pode conferir antes de virar execução:
`POST /api/conversas/{id}/verificar` (`orchestrator/app/conversa_verificar.py`; no VVPost, **Rodar os gates** e
**Gates e Revisor** no balão da conversa) roda o passo `gates` do `vvbuilder.json` na pasta da conversa, na máquina que
a tem, e, com `"revisor": true`, o Revisor de sempre (`reviewer_agent`, o roteador, `off` desliga) com o que a pessoa
pediu na conversa no lugar da issue. Nada muda na pasta, nada vai ao Fixer e o painel Git do VVPost não recebe prévia,
que é da aprovação de uma execução. O resultado volta como uma mensagem `verificacao` (cada gate, o começo da saída do
que falhou com o log inteiro em `.vvbuilder/gates/`, o veredito e os achados), que o agente lê no turno seguinte e
que vai no pedido do Virar job. O turno de verificação ocupa a conversa como um turno do agente (409 com um rodando) e
volta depois de um reinício do orquestrador. A conversa em modo leitura não tem o que verificar (400).

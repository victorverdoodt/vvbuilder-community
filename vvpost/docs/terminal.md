## Assumir um job no terminal

Um job parado (nos gates, que falhou ou que espera aprovação) pode ir para a máquina de uma pessoa e voltar para a
esteira: ela abre o que os agentes fizeram na própria CLI, mexe junto com ela e devolve, e os gates, o Revisor e a
aprovação seguem como sempre (`orchestrator/app/assumir.py`).

Na pasta do repositório do job:

```bash
python3 scripts/assumir.py 123                 # ou: curl -fsS http://localhost:8090/api/assumir.py | python3 - 123
# ... trabalhe na pasta ../<repo>-job-123 com a CLI que abriu ...
cd ../<repo>-job-123 && python3 /caminho/assumir.py devolver
python3 scripts/assumir.py soltar 123          # desiste sem mudar nada
```

- **Assumir** (`POST /api/jobs/{id}/assumir`) marca o job como da pessoa e devolve o checkpoint dele (o commit de base
  e o patch do que os agentes fizeram, o mesmo que leva o job de uma máquina para outra) e o contexto. O script cria um
  worktree na base, na branch `vvbuilder/job-<id>`, aplica o patch sem commit e grava o contexto em
  `.vvbuilder/job-<id>.md`, fora do Git: o pedido, o plano, o que os últimos gates e o Revisor acusaram, os pedidos de
  mudança e as últimas ações do agente como foram (a passagem literal).
- **A CLI** é a do job (Claude Code, Codex, Gemini ou OpenCode; `--cli` troca, `--cli nenhuma` não abre), interativa,
  com o login que a pessoa já fez nela: o script não lê nem passa credencial. A sessão do worker fica no sandbox dele;
  a local é nova, com o contexto no lugar dela, como quando o Fixer começa uma sessão nova.
- **Devolver** (`POST /api/jobs/{id}/devolver`) manda tudo o que mudou sobre a base (commitado ou não, arquivos novos
  inclusive). Vira o checkpoint do job com `forcar`, como na volta a uma rodada: a máquina que pegar o passo refaz a pasta
  dele, e o job volta nos gates. Sem mudança, o job só é solto.
- Enquanto o job está com a pessoa, o painel não aprova, não retoma nem volta rodada (409), e o alerta de job parado não
  mexe nele. A devolução leva a versão do checkpoint que ela pegou: se outro caminho mudou o checkpoint depois, ela é
  recusada, sem sobrescrever.

No VVPost, o plugin `vvpost-vvbuilder` põe **Assumir no terminal** no chat e no Explorador; o aviso traz a linha do
`curl` para colar no terminal.

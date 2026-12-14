"""O lado de dentro do sandbox (sandbox.py): lê {"nonce", "task"} da entrada, roda o passo com o código de sempre
(steps.py) e devolve cada evento como uma linha JSON com o nonce (log, artefato, execução do agente, resultado).
O que não é desse protocolo (um print, a saída de um processo perdido) o worker mostra como log."""

from __future__ import annotations

import json
import os
import sys
import threading
import traceback


def main() -> int:
    # A saída do protocolo fica com uma cópia do stdout; o resto (prints) vai para o stderr.
    out = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)
    lock = threading.Lock()
    # A primeira linha é o passo; com o agente em outro contêiner, as seguintes são a saída da CLI (agente_remoto.py).
    data = json.loads(sys.stdin.readline())
    nonce, task = data["nonce"], data["task"]
    # A conta que o roteador escolheu para o passo (login_cli.py): a CLI roda com a pasta dela.
    from . import login_cli
    login_cli.definir_conta(login_cli.conta_da_tarefa(task), login_cli.cliente_da_tarefa(task))
    login_cli.definir_ambiente(data.get("ambiente_conta"))

    def emit(_type: str, **fields) -> None:
        line = json.dumps({"n": nonce, "t": _type, **fields}, ensure_ascii=False)
        # A linha começa e termina com \n: um texto sem fim de linha que tenha ido para o mesmo fluxo antes (job #301: o
        # aviso da auditoria e o resultado chegaram colados) não a engole.
        with lock:
            out.write("\n" + line + "\n")
            out.flush()

    from . import agente_remoto, notas_gerente, observe, ponte_mcp, steps
    from .util import Cancelled, Pausado, arquivo_de_cancelamento, arquivo_de_pausa, use_retomada, watch_cancel_arquivo, watch_pause

    log = lambda line: emit("log", line=str(line).rstrip("\n")[:4000])
    upload = lambda name, kind, content: emit("upload", name=name, kind=kind, content=content)
    observe.use_observer(lambda run: emit("agent_run", run=run))
    if data.get("agente_remoto"):
        agente_remoto.usar_canal(emit, sys.stdin)
    from . import preparo
    # O ccache do passo (preparo.py): o dos agentes no plano e no código, só o da principal nos gates.
    os.environ.update(preparo.ambiente_do_passo(task.get("step", ""), task.get("_preparo"),
                                                f"{os.environ.get('WORKER_DATA', '/data')}/work/job-{task['job']['id']}/repo"))
    watch_pause(arquivo_de_pausa(int(task["job"]["id"])))
    watch_cancel_arquivo(arquivo_de_cancelamento(int(task["job"]["id"])))
    # A nota viva (nota_viva.py) roda aqui dentro, onde o agente roda: sem isto o passo nunca a ligava (o worker de fora
    # liga a dele, mas a sessão do agente é daqui; DW3, 05/11: a nota 164 chegou no meio do fix-18 e só o fix-19 a leu).
    notas_gerente.comecar(task)
    use_retomada(task.get("_retomar_sessao"))
    gates = task.get("step", "") in preparo.PASSOS_GATES
    if gates:
        preparo.zerar_ccache()
    try:
        value = steps.dispatch(task, log, upload)
        if gates and (cc := preparo.estatistica_ccache()):
            log(f"[ccache] {task.get('step')}: {cc['acertos']} acerto(s) ({cc['remoto']} do cache da principal) e "
                f"{cc['faltas']} falta(s): {cc['taxa']:.0%}")
            if isinstance(value, dict):
                value["ccache"] = cc
        if isinstance(value, dict) and (medidas := ponte_mcp.medidas()):
            value["mcps_medidos"] = medidas  # cada MCP aberto pela ponte, para o orquestrador decidir como organizá-lo
        emit("result", value=value)
    except Cancelled:
        emit("cancelled")
    except Pausado as e:
        emit("pausado", sessao=e.session)
    except Exception as e:
        log(traceback.format_exc())
        emit("error", message=str(e))
    return 0


if __name__ == "__main__":
    sys.exit(main())

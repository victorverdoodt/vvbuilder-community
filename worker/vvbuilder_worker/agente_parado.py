"""A CLI do agente presa num comando que não devolve o shell (agents._cli e agents._executar)."""
from __future__ import annotations

import time

# A CLI que fica sem evento nenhum por PARADO_S está presa num comando que não devolve o shell (job 530, 09/11: um
# servidor subido com `&` segurou o shell do OpenCode por 23 min, até a janela de 30 min fechar). O worker para a
# execução e ela retoma a sessão com RETOMADA_PARADO, dentro das continuações por tempo. 0 desliga.
PARADO_S = 900
MOTIVO_PARADO = "parado:"
RETOMADA_PARADO = ("A execução anterior deste passo ficou {min} min sem nenhum evento e foi parada (o processo que ela tinha "
                   "aberto também): um comando não devolveu o shell, como um servidor subido com `&` ou um processo que espera "
                   "entrada. O que ela já mudou está no repositório (veja `git status` e `git diff`): continue de onde parou, sem "
                   "refazer. Para subir a aplicação, use o `subir_app` do navegador (quando houver) ou "
                   "`setsid nohup <comando> > /tmp/app.log 2>&1 < /dev/null &`, e rode o resto com `timeout`.")


def parado(ultimo: float, agora: float | None = None) -> str | None:
    """O motivo de parar a CLI sem evento há PARADO_S (veja RETOMADA_PARADO), ou None."""
    sem = (agora if agora is not None else time.monotonic()) - ultimo
    if PARADO_S and sem >= PARADO_S:
        return f"{MOTIVO_PARADO} {int(sem // 60)} min sem nenhum evento da CLI (um comando que não devolveu o shell)"
    return None


def retomada(sessao: str | None, original: str, novas: str) -> tuple[str, str | None]:
    """O prompt e a sessão da continuação depois de parada: a nota na sessão retomada, ou o prompt inteiro com ela."""
    volta = RETOMADA_PARADO.format(min=PARADO_S // 60)
    prompt = volta if sessao else f"{original}\n\n{volta}"
    return (f"{prompt}\n\n{novas}" if novas else prompt), sessao or None


def marcar(stream) -> list[float]:
    """Liga o relógio do último evento ao stream da CLI: cada linha lida o renova."""
    ultimo = [time.monotonic()]
    feed = stream.feed

    def ao_vivo(line: str) -> list[str]:
        ultimo[0] = time.monotonic()
        return feed(line)
    stream.feed = ao_vivo
    return ultimo

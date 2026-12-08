"""Ajuste adaptativo dos CPUs do sandbox por passo, no espírito do physarum (condutancia.py no orquestrador).

O limite fixo (VVBUILDER_SANDBOX_CPUS, VVBUILDER_SANDBOX_LIMITES) erra para os dois lados: no DW3 o code ficou no teto
de 2 CPUs (198%) numa máquina de 12 com 5 em uso, e os gates com 2 CPUs levavam o triplo do que levaram com 6. Aqui
cada passo é um tubo com uma condutância (CPUs). Enquanto o passo roda, o worker lê o contêiner do job (docker stats) a
cada PERIODO_S; no fim do passo a condutância anda na direção do que ele usou:

    no teto (p90 >= 90% do limite)   o tubo engrossa: alvo 1,5 × o limite (1,25 sem fila do passo no orquestrador),
                                     só se a máquina tem folga (a CPU dela, do /proc/stat durante o passo, abaixo de 85%);
    abaixo do teto                   o tubo afina até o que usou com folga (1,25 × p90, nunca abaixo do maior pico lido),
                                     sem passar do piso do passo (PISOS: 2 para code, fix, gates e evidence).

    c <- c + TAXA × (alvo - c), dentro da faixa do dono (LIMITES, "code,fix=1-6;gates=2-10") e do teto
    global (TETO: fração das CPUs da máquina, ou um número de CPUs) menos o que os outros sandboxes
    de pé estão usando.

VVBUILDER_AJUSTE: "observar" (o padrão) só mede e recomenda (no heartbeat, para o painel, e no log do passo); "aplicar"
passa a recomendação ao sandbox (docker update --cpus a cada passo); "0" desliga. O passo com "ajuste": "aplicar" (o
projeto com a esteira nova regulador) aplica só no job dele, com o worker em "observar". Memória só se recomenda (o pico com
folga): baixar a memória sozinho mata o passo por OOM. O estado fica em WORKER_DATA/ajuste.json.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Callable

from . import carga

MODO = (os.environ.get("VVBUILDER_AJUSTE") or "observar").strip().lower()
LIMITES = ""
TETO = "0.85"
PERIODO_S = 20.0
DATA = os.environ.get("WORKER_DATA", "/data")

TAXA = 0.5          # quanto a condutância anda para o alvo a cada passo medido
SATURADO = 0.9      # p90 do uso acima disso, do limite, é "no teto"
FOLGA_HOST = 0.85   # carga de 1 minuto acima disso, das CPUs, não deixa o tubo engrossar
MIN_AMOSTRAS = 3
MINIMO = 0.5
# O piso de quem roda o código (build, o jogo, os testes): os picos curtos passam entre duas leituras do docker stats, e
# no DW3 o code ia a 2 CPUs ao rodar o jogo com p90 de 1,2.
PISOS = {"code": 2.0, "fix": 2.0, "gates": 2.0, "evidence": 2.0, "oracle": 1.0}

_lock = threading.Lock()
_estado: dict[str, dict] = {}
_de_pe: dict[int, float] = {}   # job -> CPUs do sandbox com passo rodando agora
_carregado = False


def ligado() -> bool:
    return MODO not in ("0", "", "nao", "não", "off")


# Os jobs em que o orquestrador pediu "aplicar" (esteira nova regulador, por projeto), com o worker em "observar".
_jobs_aplicando: set[int] = set()


def definir_job(job_id: int, modo: str | None) -> None:
    """O modo que o passo pediu ("aplicar" no projeto com o regulador ligado); sem pedido, vale o do worker."""
    if modo == "aplicar":
        _jobs_aplicando.add(int(job_id))
    else:
        _jobs_aplicando.discard(int(job_id))


def aplicando(job_id: int | None = None) -> bool:
    """O worker em "aplicar", ou o job com o pedido do projeto. Com VVBUILDER_AJUSTE=0 nada aplica: o dono desligou."""
    return MODO == "aplicar" or (ligado() and job_id is not None and int(job_id) in _jobs_aplicando)


def arquivo() -> str:
    return os.path.join(DATA, "ajuste.json")


def faixa(passo: str | None, cpus: int | None = None) -> tuple[float, float]:
    """(mínimo, máximo) do passo: a do dono, senão o piso do passo até o teto global."""
    return faixas().get(passo or "") or (PISOS.get(passo or "", MINIMO), teto_cpus(cpus))


def faixas() -> dict[str, tuple[float, float]]:
    """LIMITES: "code,fix=1-6;gates=2-10" -> {passo: (mínimo, máximo)}."""
    out: dict[str, tuple[float, float]] = {}
    for parte in LIMITES.split(";"):
        passos, _, valor = parte.partition("=")
        lo, _, hi = valor.partition("-")
        try:
            faixa = (float(lo or MINIMO), float(hi or teto_cpus()))
        except ValueError:
            continue
        for p in passos.split(","):
            if p.strip():
                out[p.strip()] = faixa
    return out


def teto_cpus(cpus: int | None = None) -> float:
    """O teto global dos sandboxes juntos: fração (até 1) das CPUs da máquina, ou um número de CPUs."""
    total = cpus or carga.cpus()
    try:
        v = float(TETO)
    except ValueError:
        v = 0.85
    return round(v * total if v <= 1 else min(v, total), 2)


def _carregar() -> None:
    global _carregado
    if _carregado:
        return
    _carregado = True
    try:
        with open(arquivo()) as f:
            dados = json.load(f)
        if isinstance(dados, dict):
            _estado.update({k: v for k, v in dados.items() if isinstance(v, dict)})
    except (OSError, ValueError):
        pass


def _gravar() -> None:
    try:
        os.makedirs(DATA, exist_ok=True)
        tmp = arquivo() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(_estado, f)
        os.replace(tmp, arquivo())
    except OSError:
        pass


# ---------------------------------------------------------------- a leitura do contêiner

_MEM = re.compile(r"\s*([\d.]+)\s*([kmgt]?i?b)\s*", re.I)


def _mb(texto: str) -> float | None:
    m = _MEM.fullmatch(texto)
    if not m:
        return None
    unidade = m.group(2).lower().rstrip("b").rstrip("i")
    return float(m.group(1)) * 1024 ** " kmgt".index(unidade or " ") / (1024 * 1024)


def ler_stats(linha: str) -> tuple[float, float, float] | None:
    """"198.50%|1.2GiB / 6GiB" (docker stats --format "{{.CPUPerc}}|{{.MemUsage}}") -> (CPUs em uso, MB, MB do limite)."""
    cpu, _, mem = linha.strip().partition("|")
    usado, _, limite = mem.partition("/")
    try:
        cores = float(cpu.strip().rstrip("%")) / 100
    except ValueError:
        return None
    mb, lim = _mb(usado), _mb(limite)
    if mb is None or lim is None:
        return None
    return cores, mb, lim


def tempos_cpu(stat: str = "/proc/stat") -> tuple[int, int] | None:
    """(ocupado, total) em ticks, da linha "cpu" do /proc/stat (a máquina toda); None se não der para ler."""
    try:
        with open(stat) as f:
            campos = [int(x) for x in f.readline().split()[1:]]
    except (OSError, ValueError):
        return None
    if len(campos) < 4:
        return None
    ocioso = campos[3] + (campos[4] if len(campos) > 4 else 0)  # idle + iowait
    total = sum(campos[:8])  # guest e guest_nice já estão em user e nice
    return total - ocioso, total


def ocupacao_entre(antes: tuple[int, int] | None, depois: tuple[int, int] | None) -> float | None:
    """A fração das CPUs da máquina ocupada entre as duas leituras (0 a 1)."""
    if not antes or not depois or depois[1] <= antes[1]:
        return None
    return max(0.0, min(1.0, (depois[0] - antes[0]) / (depois[1] - antes[1])))


def ler_disco(campo: str) -> float | None:
    """O que o contêiner já gravou em disco, em MB, do BlockIO do docker stats ("1.2MB / 340MB": lido / gravado)."""
    _, _, gravado = campo.partition("/")
    return _mb(gravado) if gravado.strip() else None


_nvidia: list[str | None] = []


def ler_gpu(rodar: Callable[..., subprocess.CompletedProcess] | None = None) -> tuple[float, float] | None:
    """(% de uso, MB) da GPU da máquina inteira, pelo nvidia-smi; None sem GPU. É da máquina, não do contêiner: a forja
    (orchestrator/app/forja.py) só atribui a uma ferramenta o que subiu enquanto ela rodava."""
    if not _nvidia:
        _nvidia.append(shutil.which("nvidia-smi"))
    if not _nvidia[0]:
        return None
    try:
        r = (rodar or subprocess.run)([_nvidia[0], "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
                                      capture_output=True, text=True, timeout=10)
        linhas = [x.split(",") for x in r.stdout.strip().splitlines() if x.strip()] if r.returncode == 0 else []
        return (sum(float(a) for a, _ in linhas), sum(float(b) for _, b in linhas)) if linhas else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


SERIE_MAX = 360  # pontos da série do passo no resultado (2 h a cada 20 s); passou, fica um a cada dois


class Amostrador:
    """Lê o contêiner a cada PERIODO_S enquanto o passo roda (uma thread; o docker stats leva ~2 s). Além das amostras da
    condutância, guarda a série no tempo (CPU, memória, disco gravado e a GPU da máquina) para a forja atribuir o recurso
    a cada ferramenta que o agente chamou."""

    def __init__(self, contener: str, job_id: int, cpus: float,
                 rodar: Callable[..., subprocess.CompletedProcess] | None = None, periodo: float | None = None):
        self.contener, self.job_id, self.cpus = contener, job_id, cpus
        self.amostras: list[tuple[float, float, float]] = []
        self.serie: list[tuple] = []  # (instante, CPUs, MB, MB gravados no disco, % da GPU, MB da GPU)
        self._rodar = rodar or (lambda *a: subprocess.run(["docker", *a], capture_output=True, text=True, timeout=30))
        self._periodo = PERIODO_S if periodo is None else periodo
        self._parar = threading.Event()
        self._t = threading.Thread(target=self._loop, daemon=True, name=f"ajuste-{job_id}")
        self._cpu0: tuple[int, int] | None = None
        self.ocupacao: float | None = None  # a CPU da máquina toda durante o passo (o /proc/stat), para o registrar

    def iniciar(self) -> "Amostrador":
        with _lock:
            _de_pe[self.job_id] = self.cpus
        self._cpu0 = tempos_cpu()
        self._t.start()
        return self

    def _loop(self) -> None:
        while not self._parar.wait(self._periodo):
            try:
                r = self._rodar("stats", "--no-stream", "--format", "{{.CPUPerc}}|{{.MemUsage}}|{{.BlockIO}}", self.contener)
            except (OSError, subprocess.TimeoutExpired):
                continue
            partes = r.stdout.strip().split("|") if r.returncode == 0 else []
            if partes and (a := ler_stats("|".join(partes[:2]))):
                self.amostras.append(a)
                disco = ler_disco(partes[2]) if len(partes) > 2 else None
                gpu = ler_gpu()
                self.serie.append((round(time.time(), 1), round(a[0], 2), round(a[1]), None if disco is None else round(disco, 1),
                                   *(gpu or (None, None))))
                if len(self.serie) > SERIE_MAX:
                    self.serie = self.serie[::2]

    def parar(self) -> list[tuple[float, float, float]]:
        self._parar.set()
        self._t.join(35)
        self.ocupacao = ocupacao_entre(self._cpu0, tempos_cpu())
        with _lock:
            _de_pe.pop(self.job_id, None)
        return self.amostras


# ---------------------------------------------------------------- a condutância

def _p90(xs: list[float]) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(0.9 * len(s)))]


def _meio(x: float) -> float:
    return max(MINIMO, math.floor(x * 2 + 0.5) / 2)


def registrar(passo: str, amostras: list[tuple[float, float, float]], cpus: float, fila: dict | None = None,
              host: dict | None = None, log: Callable[[str], None] | None = None) -> dict | None:
    """Fim do passo: atualiza a condutância do passo com o que ele usou. Devolve o estado do passo (None: poucas amostras)."""
    if not ligado() or len(amostras) < MIN_AMOSTRAS or cpus <= 0:
        return None
    host = host or carga.medir()
    fila = fila or {}
    uso = _p90([a[0] for a in amostras])
    pico = max(a[1] for a in amostras)
    limite_mb = amostras[-1][2]
    no_teto = uso >= SATURADO * cpus
    # A CPU ocupada da máquina durante o passo (o Amostrador lê o /proc/stat). Sem ela, a carga de 1 minuto sobre as CPUs,
    # limitada a 100%: a carga conta também quem espera CPU e disco, e passava de 100% (171% no PC com 12 núcleos).
    ocupacao = host.get("ocupacao")
    if ocupacao is None:
        ocupacao = min(1.0, (host.get("load1") or 0) / (host.get("cpus") or 1))
    com_fila = bool(fila.get("na_fila")) or (fila.get("fila_s") or 0) > 60
    if no_teto and ocupacao < FOLGA_HOST:
        alvo = cpus * (1.5 if com_fila else 1.25)
    elif no_teto:
        alvo = cpus  # a máquina está cheia: segura
    else:
        # O que usou com folga, e nunca abaixo do maior pico lido (o jogo, o link).
        alvo = max(uso * 1.25, max(a[0] for a in amostras))
    lo, hi = faixa(passo, host.get("cpus"))
    with _lock:
        _carregar()
        e = _estado.setdefault(passo, {"cpus": cpus, "n": 0, "no_teto": 0})
        c = float(e.get("cpus") or cpus)
        c = min(hi, max(lo, c + TAXA * (alvo - c)))
        e.update({"cpus": round(c, 3), "n": int(e.get("n") or 0) + 1, "no_teto": int(e.get("no_teto") or 0) + int(no_teto),
                  "limite": cpus, "uso_p90": round(uso, 2), "mem_pico_mb": round(pico), "mem_limite_mb": round(limite_mb),
                  "ocupacao": round(ocupacao, 2), "fila_s": fila.get("fila_s"), "na_fila": fila.get("na_fila"),
                  "em": int(time.time())})
        _gravar()
        rec = dict(e)
    aprendido = recomendar(passo, cpus, teto=False)
    agora = recomendar(passo, cpus)
    if log and abs(aprendido - cpus) >= 0.5:
        verbo = "aplico" if aplicando() else "recomendo"
        aperto = f" (com os outros sandboxes de pé, o teto global daria {agora:g} agora)" if agora < aprendido else ""
        log(f"[ajuste] {passo}: usou {uso:.2f} de {cpus:g} CPUs (p90{', no teto' if no_teto else ''}), CPU da máquina a "
            f"{ocupacao:.0%}{', com fila' if com_fila else ''}: {verbo} {aprendido:g} no próximo{aperto}")
    return rec


def recomendar(passo: str | None, atual: float, job_id: int | None = None, teto: bool = True) -> float:
    """Os CPUs que o passo deve ter: a condutância dele e, com teto, dentro do teto global menos os outros sandboxes de
    pé, mas nunca abaixo do piso do passo (o aperto divide o que sobra, não deixa o passo sem CPU)."""
    with _lock:
        _carregar()
        e = _estado.get(passo or "")
        outros = sum(v for j, v in _de_pe.items() if j != job_id)
    try:
        c = float(e["cpus"]) if e else None
    except (KeyError, TypeError, ValueError):
        c = None  # ajuste.json estragado: fica o configurado
    if c is None:
        return atual
    if not teto:
        return _meio(c)
    piso = faixa(passo)[0]
    return _meio(max(min(c, teto_cpus() - outros), min(piso, c)))


def cpus_do_passo(passo: str | None, configurado: str, job_id: int | None = None) -> str:
    """O que o sandbox usa: o configurado, ou a recomendação com VVBUILDER_AJUSTE=aplicar (ou o job pedindo)."""
    if not aplicando(job_id):
        return configurado
    try:
        atual = float(configurado)
    except ValueError:
        return configurado
    return f"{recomendar(passo, atual, job_id):g}"


def memoria_recomendada(passo: str) -> int | None:
    """MB: o pico do passo com 30% de folga, arredondado a 256 MB (só recomendação)."""
    e = _estado.get(passo) or {}
    try:
        pico = float(e.get("mem_pico_mb") or 0)
    except (TypeError, ValueError):
        return None
    return int(-(-pico * 1.3 // 256) * 256) if pico else None


def estado() -> dict:
    """Para o heartbeat (painel): o modo, o teto e, por passo, o limite, o uso, a recomendação. Nunca levanta: um erro
    aqui pularia o heartbeat inteiro e o orquestrador daria o worker por morto."""
    try:
        return _estado_painel()
    except Exception as e:
        return {"modo": MODO, "erro": str(e)[:200]}


def _estado_painel() -> dict:
    if not ligado():
        return {"modo": "desligado"}
    with _lock:
        _carregar()
        passos = {p: dict(e) for p, e in _estado.items()}
    for p, e in passos.items():
        e["recomendado"] = recomendar(p, float(e.get("limite") or 0))
        e["mem_recomendada_mb"] = memoria_recomendada(p)
    return {"modo": MODO, "teto_cpus": teto_cpus(), "passos": passos}

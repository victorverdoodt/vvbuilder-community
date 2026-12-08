"""O índice próprio do projeto: que arquivos uma issue vai precisar, pelo que o projeto já ensinou. Sem modelo, sem vetor.

Três fontes que só a esteira tem, todas do registro:

    texto     cada arquivo vira um documento com as palavras do caminho e as das issues dos jobs que o tocaram
              (os identificadores quebrados em camelCase e snake_case)
    uso       os arquivos que os agentes abriram ou mudaram em cada job (blocos.tocados nas execuções de code e fix)
    vizinhos  os arquivos tocados no mesmo job ficam ligados, com peso pelo número de jobs juntos (o "mudam juntos" do
              git, só que do que o agente precisou ler também)

A busca é BM25 sobre os documentos, com os caminhos que a issue cita como sementes fortes, seguida de PageRank
personalizado no grafo dos vizinhos (o repo map do Aider faz o mesmo sobre o grafo de símbolos): o arquivo que costuma
andar com os achados sobe, mesmo sem palavra em comum com a issue. Determinística: o mesmo registro dá a mesma lista.

O replay (avaliar) mede de graça o que o índice valeria: para cada job, o índice só com os jobs de antes dele, a lista
dos K primeiros contra os arquivos que o agente tocou de fato, e contra o que o prompt de hoje já citava. Os arquivos
que o índice acha e o prompt não citava são buscas que o agente faria sozinho (replay.BUSCA_TOKENS cada).

    GET /api/esteira/indice?repo=dono/r&k=10      o replay do repositório (recall@K do índice e do prompt de hoje)
    GET /api/repos/{name}/indice?q=texto           a lista para um texto, em sombra

O mecanismo "indice" (desligado por padrão, braço "indice" da campanha) põe a lista no prompt do Planner e do Coder.
"""

from __future__ import annotations

import math
import re
import time
from collections import Counter, defaultdict
from typing import Any, Iterable

from fastapi import APIRouter

from .. import db
from . import blocos, replay

router = APIRouter()

K = 10
K1, B = 1.2, 0.75
AMORTECE = 0.5          # PageRank: a fração que anda pelo grafo a cada passo (o resto volta às sementes)
ITERACOES = 20
SEMENTES = 30
PESO_CITADO = 5.0       # o caminho que a issue cita vale como 5 vezes a melhor nota do BM25
MAX_ARQUIVOS_JOB = 40   # job que tocou mais que isso (uma migração, um format) não liga todos com todos
MIN_JOBS = 5            # o replay só pontua o job que tem ao menos estes antes dele
EXECUCOES = 2000
BLOCO_MAX = 1500

_PARADA = set("""the and for with that this from into not are was were has have but you your all any can will
de da do das dos em no na nos nas um uma uns umas para por com sem que se ao aos as os ou mais menos ser esta este
isso essa esse quando onde como sobre entre depois antes deve fazer tem nao sim ja so pelo pela pelos pelas
src lib test tests app index main""".split())
_PALAVRA = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_SANDBOX = re.compile(r"^.*?/job-\d+/[^/]+/")


def termos(texto: str) -> list[str]:
    """As palavras de um texto ou caminho, com os identificadores quebrados (pedidoService → pedido, service)."""
    out = []
    for w in _PALAVRA.findall(texto or ""):
        for p in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+", w):
            p = p.lower()
            if len(p) > 4 and p.endswith("s") and not p.endswith("ss"):
                p = p[:-1]  # o plural (pedidos, errors) vira o singular: a issue e o caminho raramente concordam
            if len(p) >= 3 and p not in _PARADA and not p.isdigit():
                out.append(p)
    return out


def normalizar(p: str) -> str:
    """O caminho relativo ao repositório: sem a pasta do job no sandbox, sem ./ e sem a barra do começo."""
    return _SANDBOX.sub("", p).removeprefix("./").lstrip("/")


class Indice:
    def __init__(self) -> None:
        self.docs: dict[str, Counter] = {}
        self.vizinhos: dict[str, Counter] = defaultdict(Counter)
        self.jobs = 0

    def adicionar(self, issue: str, arquivos: Iterable[str]) -> None:
        arqs = sorted({normalizar(a) for a in arquivos if a and normalizar(a)})
        if not arqs:
            return
        self.jobs += 1
        ts = termos(issue)
        for a in arqs:
            if a not in self.docs:
                self.docs[a] = Counter(termos(a.replace("/", " ").replace(".", " ")) * 2)
            self.docs[a].update(ts)
        if len(arqs) <= MAX_ARQUIVOS_JOB:
            for i, a in enumerate(arqs):
                for b in arqs[i + 1:]:
                    self.vizinhos[a][b] += 1
                    self.vizinhos[b][a] += 1

    def bm25(self, consulta: list[str]) -> dict[str, float]:
        if not self.docs or not consulta:
            return {}
        n = len(self.docs)
        tam = {d: sum(c.values()) for d, c in self.docs.items()}
        media = sum(tam.values()) / n
        df = Counter(t for c in self.docs.values() for t in c)
        notas: dict[str, float] = {}
        for t in set(consulta):
            if t not in df:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            for d, c in self.docs.items():
                f = c.get(t, 0)
                if f:
                    notas[d] = notas.get(d, 0.0) + idf * f * (K1 + 1) / (f + K1 * (1 - B + B * tam[d] / media))
        return notas

    def _casar(self, citado: str) -> list[str]:
        return [d for d in self.docs if d == citado or d.endswith("/" + citado) or citado.endswith("/" + d)]

    def buscar(self, issue: str, k: int = K) -> list[tuple[str, float]]:
        """Os K arquivos mais prováveis para a issue, com a nota (ordem estável: nota, depois o caminho)."""
        notas = self.bm25(termos(issue))
        topo = max(notas.values(), default=1.0)
        sementes = dict(sorted(notas.items(), key=lambda kv: (-kv[1], kv[0]))[:SEMENTES])
        for c in blocos.caminhos(issue):
            for d in self._casar(normalizar(c)):
                sementes[d] = sementes.get(d, 0.0) + PESO_CITADO * topo
        total = sum(sementes.values())
        if not total:
            return []
        s = {d: v / total for d, v in sementes.items()}
        r = dict(s)
        for _ in range(ITERACOES):
            novo = {d: (1 - AMORTECE) * v for d, v in s.items()}
            for d, v in r.items():
                viz = self.vizinhos.get(d)
                if not viz:
                    novo[d] = novo.get(d, 0.0) + AMORTECE * v  # sem vizinhos, a massa fica
                    continue
                soma = sum(viz.values())
                for e, w in viz.items():
                    novo[e] = novo.get(e, 0.0) + AMORTECE * v * w / soma
            r = novo
        return sorted(((d, round(v, 6)) for d, v in r.items()), key=lambda kv: (-kv[1], kv[0]))[:k]


def bloco(lista: list[tuple[str, float]]) -> str:
    """A seção do prompt (mecanismo "indice"): os arquivos prováveis, como pista e não como ordem."""
    if not lista:
        return ""
    out = ("## Arquivos prováveis (índice do projeto)\n\nOs jobs anteriores deste repositório com issues parecidas tocaram "
           "estes arquivos, do mais provável ao menos. É pista para começar a leitura, não lista do que mudar.\n\n"
           + "\n".join(f"- `{d}`" for d, _ in lista))
    return out[:BLOCO_MAX]


# ------------------------------------------------------------------ o registro

def episodios(repo: str, limite: int = EXECUCOES) -> list[dict[str, Any]]:
    """Por job do repositório, em ordem de criação: a issue, os arquivos que code e fix tocaram e o que o prompt do
    primeiro code citava."""
    rows = db.q("""SELECT j.id AS job_id, j.issue, j.created_at, r.step, r.data->>'prompt' AS prompt, r.data->'events' AS events
                   FROM agent_runs r JOIN jobs j ON j.id = r.job_id
                   WHERE j.repo = %s AND (r.step = 'code' OR r.step LIKE 'fix%%') AND jsonb_typeof(r.data->'events') = 'array'
                   ORDER BY j.created_at, j.id, r.id LIMIT %s""", repo, limite)
    por: dict[int, dict] = {}
    for r in rows:
        e = por.setdefault(r["job_id"], {"job_id": r["job_id"], "issue": r["issue"] or "", "em": r["created_at"], "tocados": set(), "prompt": None})
        e["tocados"] |= {normalizar(p) for p in blocos.tocados(r["events"])}
        if r["step"] == "code" and e["prompt"] is None:
            e["prompt"] = r["prompt"] or ""
    return [e for e in por.values() if e["tocados"]]


def _achou(alvo: set[str], lista: Iterable[str]) -> set[str]:
    lista = list(lista)
    return {a for a in alvo if any(a == d or a.endswith("/" + d) or d.endswith("/" + a) for d in lista)}


def avaliar(eps: list[dict], k: int = K) -> dict[str, Any]:
    """O replay: cada job com o índice dos jobs de antes. Pura."""
    idx = Indice()
    casos = []
    for i, e in enumerate(eps):
        if i >= MIN_JOBS:
            lista = [d for d, _ in idx.buscar(e["issue"], k)]
            alvo = e["tocados"]
            citados = {normalizar(c) for c in blocos.caminhos(e.get("prompt") or "")}
            achou, prompt = _achou(alvo, lista), _achou(alvo, citados)
            casos.append({"job_id": e["job_id"], "alvo": len(alvo), "indice": len(achou), "prompt": len(prompt),
                          "novos": len(achou - prompt), "acertos_no_topo": len(_achou(alvo, lista[:3]))})
        idx.adicionar(e["issue"], e["tocados"])
    n = len(casos)
    soma = lambda c: sum(x[c] for x in casos)  # noqa: E731
    alvo = soma("alvo")
    return {"k": k, "jobs": len(eps), "pontuados": n,
            "recall_indice": round(soma("indice") / alvo, 4) if alvo else None,
            "recall_prompt": round(soma("prompt") / alvo, 4) if alvo else None,
            "novos_por_job": round(soma("novos") / n, 2) if n else None,
            "tokens_poupados_por_job": round(soma("novos") / n * replay.BUSCA_TOKENS) if n else None,
            "precisao_indice": round(soma("indice") / (n * k), 4) if n else None,
            "casos": casos[-50:]}


CACHE_S = 600.0
_cache: dict[str, tuple[float, Indice]] = {}


def do_repo(repo: str, agora: float | None = None) -> Indice:
    """O índice do repositório com todo o registro, guardado CACHE_S segundos no processo."""
    agora = agora or time.time()
    if repo in _cache and agora - _cache[repo][0] < CACHE_S:
        return _cache[repo][1]
    idx = Indice()
    for e in episodios(repo):
        idx.adicionar(e["issue"], e["tocados"])
    _cache[repo] = (agora, idx)
    return idx


@router.get("/api/esteira/indice")
def api_avaliar(repo: str, k: int = K) -> dict:
    return {"repo": repo, **avaliar(episodios(repo), max(1, min(k, 50)))}


@router.get("/api/repos/{name}/indice")
def api_buscar(name: str, q: str, k: int = K) -> dict:
    idx = do_repo(name)
    return {"repo": name, "arquivos": len(idx.docs), "jobs": idx.jobs, "lista": idx.buscar(q, max(1, min(k, 50)))}

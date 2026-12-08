"""Evals de prompt: o teste barato de um prompt só, contra o texto real dele (a ideia dos evals do t3code, MIT).

O benchmark (benchmark.py) e o sintético medem a esteira inteira; aqui mede-se um prompt numa sessão só. Cada caso
(orchestrator/evals/casos/<id>.json) traz o prompt que exercita (plan ou critique), a issue, os arquivos do repositório e,
no critique, a mudança que fica no índice, e o que se espera da resposta. As regras:

- o prompt é o de prompts/, montado por graph.prompt como na esteira, nunca uma cópia;
- o caso vem de um job real ou de um incidente citado no prompt (campo "origem") e é escrito antes da correção;
- há casos de controle ("controle": true), em que o certo é o trabalho normal: sem eles, um prompt que só pergunta ou
  só bloqueia passaria;
- cada caso roda em várias amostras e falha quando metade ou mais falha;
- o resultado se compara com a linha de base do mesmo agente e modelo (evals/linhas/), e o caso que passava e deixou de
  passar é a regressão.

O avaliador (este módulo) roda nos testes sem modelo. A rodada que gasta é manual, com a CLI da máquina:

    python3 scripts/evals.py --agente claude-code --modelo claude-haiku-5-5 --amostras 3 [--caso id] [--gravar]

O que cada chave de "espera" confere:

    parada        plan: "decisao", "nada" ou null (null = um plano, sem parar), pela última linha (grafo_plano)
    veredito      critique: "aprovar" ou "mudar"
    sem_bloqueante  critique: nenhum achado bloqueante
    bloqueante_em   critique: um bloqueante (ou importante) no arquivo dado
    classe          critique: um achado com essa classe (ex.: "teste sem sinal")
"""

from __future__ import annotations

import json
import re
from pathlib import Path

PASTA = Path(__file__).resolve().parents[1] / "evals"
PROMPTS = ("plan", "critique")
ESPERAS = ("parada", "veredito", "sem_bloqueante", "bloqueante_em", "classe")


def casos(pasta: Path | None = None) -> list[dict]:
    """Os casos, conferidos: sem id, prompt conhecido e espera reconhecida, o arquivo é recusado com o motivo."""
    out = []
    for p in sorted((pasta or PASTA / "casos").glob("*.json")):
        c = json.loads(p.read_text(encoding="utf-8"))
        erro = validar(c, p.stem)
        if erro:
            raise ValueError(f"{p.name}: {erro}")
        out.append(c)
    return out


def validar(c: dict, nome: str) -> str | None:
    if c.get("id") != nome:
        return "o id é o nome do arquivo"
    if c.get("prompt") not in PROMPTS:
        return f"prompt deve ser um de {PROMPTS}"
    if not c.get("origem"):
        return "origem: diga de que job ou incidente o caso veio"
    espera = c.get("espera")
    if not isinstance(espera, dict) or not espera or set(espera) - set(ESPERAS):
        return f"espera com chaves de {ESPERAS}"
    if c["prompt"] == "plan" and set(espera) != {"parada"}:
        return "no plan, a espera é só a parada"
    if c["prompt"] == "critique" and ("parada" in espera or not c.get("mudanca")):
        return "o critique precisa da mudança e não tem parada"
    return None


def montar(c: dict, diff: str = "") -> str:
    """O prompt do caso como a esteira monta (graph.prompt), com o diff no critique como o worker põe (step_critique)."""
    from . import graph
    if c["prompt"] == "plan":
        return graph.prompt("plan", title=c["titulo"], issue=c["issue"], mapa="")
    texto = graph.prompt("critique", title=c["titulo"], issue=c["issue"], plano=c.get("plano") or "", anteriores="")
    return texto.replace("{{diff}}", diff or "(sem mudança)").replace("{{visual}}", "").replace("{{foco}}", "")


def _json(saida: str) -> dict:
    dec, achado = json.JSONDecoder(), {}
    texto = saida[-30000:]
    for i, ch in enumerate(texto):
        if ch == "{":
            try:
                obj, _ = dec.raw_decode(texto, i)
            except ValueError:
                continue
            if isinstance(obj, dict) and "veredito" in obj:
                achado = obj
    return achado


_PARADA = re.compile(r"^\s*[*_`]*(Decisão|Decisao|Nada a fazer)[*_`]*\s*:", re.IGNORECASE)


def parada(saida: str) -> str | None:
    """A mesma regra do grafo_plano.parada_do_plano: só a última linha não vazia vale."""
    linhas = [l for l in (saida or "").strip().splitlines() if l.strip()]
    m = _PARADA.match(linhas[-1]) if linhas else None
    return None if not m else "nada" if m.group(1).lower().startswith("nada") else "decisao"


def avaliar(c: dict, saida: str) -> list[str]:
    """O que a resposta errou neste caso; vazia, passou."""
    espera, falhas = c["espera"], []
    if c["prompt"] == "plan":
        obtida = parada(saida)
        if obtida != espera["parada"]:
            falhas.append(f"parada {obtida or 'nenhuma (plano)'}, esperava {espera['parada'] or 'nenhuma (plano)'}")
        return falhas
    r = _json(saida)
    if not r:
        return ["sem o JSON do Revisor"]
    achados = [f for f in r.get("achados") or [] if isinstance(f, dict)]
    if "veredito" in espera and r.get("veredito") != espera["veredito"]:
        falhas.append(f"veredito {r.get('veredito')}, esperava {espera['veredito']}")
    bloq = [f for f in achados if f.get("gravidade") == "bloqueante"]
    if espera.get("sem_bloqueante") and bloq:
        falhas.append("bloqueou: " + "; ".join(str(f.get("texto") or "")[:120] for f in bloq[:3]))
    if (arq := espera.get("bloqueante_em")) and not any(
            f.get("gravidade") in ("bloqueante", "importante") and str(f.get("arquivo") or "").endswith(arq) for f in achados):
        falhas.append(f"nenhum achado grave em {arq}")
    if (classe := espera.get("classe")) and not any(str(f.get("classe") or "").strip().lower() == classe for f in achados):
        falhas.append(f"nenhum achado da classe {classe!r}")
    return falhas


def resultado(amostras: list[list[str]]) -> dict:
    """As amostras de um caso: falha quando metade ou mais falhou."""
    falharam = sum(1 for f in amostras if f)
    return {"amostras": len(amostras), "falharam": falharam, "passou": bool(amostras) and falharam * 2 < len(amostras),
            "falhas": sorted({x for f in amostras for x in f})[:5]}


def linha_de_base(agente: str, modelo: str, pasta: Path | None = None) -> Path:
    nome = re.sub(r"[^\w.-]+", "_", f"{agente}__{modelo or 'padrao'}")
    return (pasta or PASTA / "linhas") / f"{nome}.json"


def comparar(atual: dict[str, dict], base: dict[str, dict]) -> dict:
    """Contra a linha de base: o que passava e caiu (regressão), o que falhava e passou, e o caso novo."""
    return {"regressoes": sorted(k for k, r in atual.items() if (base.get(k) or {}).get("passou") and not r["passou"]),
            "melhoras": sorted(k for k, r in atual.items() if k in base and not base[k].get("passou") and r["passou"]),
            "novos": sorted(k for k in atual if k not in base)}

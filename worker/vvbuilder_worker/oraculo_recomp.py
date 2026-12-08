"""O C gerado de uma recompilação estática, no oráculo de projeto (oraculo_servico.py, rota /recomp).

O caso é o DW3: o recompilador (psxrecomp) emite cada função do jogo como `void f_<SEG>_<ENDEREÇO>(RecompContext* ctx)`
em <SEG>_<N>.c, e uma chamada que ele não resolve em tempo de compilação vira `dw3_call(ctx, 0x<ENDEREÇO>u)`. O agente
que procura uma rotina de overlay (CARDGAME, FIGHTSTG) no Ghidra do executável principal não acha nada; aqui ele lê o
C que de fato roda, com quem chama a função e o que ela chama.

O repositório liga no vvbuilder.json, com o preparo que compila a recomp:

    "oraculo": {"recomp": {"preparo": "build-recomp", "gerado": "src/*/generated"}}

`gerado` é um glob relativo ao preparo; a primeira pasta que casa (em ordem) é a usada. O índice (função -> arquivo e
linhas, e quem chama quem) é montado uma vez por geração do preparo, na primeira consulta.
"""

from __future__ import annotations

import glob
import os
import re
import threading

# O segmento pode ter _ (CNTY_SEL): o endereço são os 8 hex do fim.
DEF = re.compile(r"^(?:static\s+)?void\s+(f_([A-Za-z0-9_]+)_([0-9A-Fa-f]{8}))\s*\(\s*RecompContext\s*\*\s*\w+\s*\)\s*\{")
CHAMA = re.compile(r"\b(f_[A-Za-z0-9_]+_[0-9A-Fa-f]{8})\s*\(")
INDIRETA = re.compile(r"\bdw3_call\s*\(\s*\w+\s*,\s*0x([0-9A-Fa-f]{8})u?\s*\)")
CORPO_MAX = 40_000
LISTA_MAX = 200

_lock = threading.Lock()
_indices: dict[str, "Indice"] = {}


class Indice:
    def __init__(self, pasta: str):
        self.pasta = pasta
        self.funcoes: dict[str, tuple[str, int, int]] = {}   # nome -> (arquivo, primeira linha, última linha), 0-based
        self.chama: dict[str, set[str]] = {}                 # nome -> nomes que ela chama (direto)
        self.indiretas: dict[str, set[int]] = {}             # nome -> endereços que ela chama por dw3_call
        self.chamadores: dict[str, set[str]] = {}            # nome -> quem a chama direto
        self.por_endereco: dict[int, list[str]] = {}         # endereço -> nomes (um por segmento)
        self.chamadores_indiretos: dict[int, set[str]] = {}  # endereço -> quem chama por dw3_call
        for arq in sorted(glob.glob(os.path.join(pasta, "*.c"))):
            self._ler(arq)
        for nome, alvos in self.chama.items():
            for a in alvos:
                self.chamadores.setdefault(a, set()).add(nome)
        for nome, ends in self.indiretas.items():
            for e in ends:
                self.chamadores_indiretos.setdefault(e, set()).add(nome)

    def _ler(self, arq: str) -> None:
        atual, inicio = None, 0
        with open(arq, encoding="utf-8", errors="replace") as f:
            for i, linha in enumerate(f):
                if atual is None:
                    m = DEF.match(linha)
                    if m:
                        atual, inicio = m.group(1), i
                        self.por_endereco.setdefault(int(m.group(3), 16), []).append(atual)
                        self.chama.setdefault(atual, set())
                        self.indiretas.setdefault(atual, set())
                    continue
                if linha.startswith("}"):
                    self.funcoes[atual] = (os.path.basename(arq), inicio, i)
                    atual = None
                    continue
                for c in CHAMA.findall(linha):
                    if c != atual:
                        self.chama[atual].add(c)
                for e in INDIRETA.findall(linha):
                    self.indiretas[atual].add(int(e, 16))

    def corpo(self, nome: str) -> str:
        arq, a, b = self.funcoes[nome]
        with open(os.path.join(self.pasta, arq), encoding="utf-8", errors="replace") as f:
            linhas = [l for i, l in enumerate(f) if a <= i <= b]
        texto = "".join(linhas)
        return texto[:CORPO_MAX] + ("\n… (cortado)\n" if len(texto) > CORPO_MAX else "")


def pasta_gerada(preparo: str, config: dict) -> str | None:
    """A pasta do C gerado: o primeiro glob `gerado` dentro do preparo `preparo` que tem .c."""
    base = os.path.realpath(os.path.join(preparo, config.get("preparo") or ""))
    for p in sorted(glob.glob(os.path.join(base, config.get("gerado") or "generated"))):
        real = os.path.realpath(p)
        if os.path.commonpath([base, real]) == base and os.path.isdir(real) and glob.glob(os.path.join(real, "*.c")):
            return real
    return None


def indice(pasta: str) -> Indice:
    with _lock:
        i = _indices.get(pasta)
        if i is None:
            _indices.clear()  # uma geração nova do preparo troca a pasta: o índice velho sai
            i = _indices[pasta] = Indice(pasta)
        return i


def _endereco(alvo: str) -> int | None:
    m = re.fullmatch(r"(?:0x)?([0-9A-Fa-f]{8})", alvo.strip())
    return int(m.group(1), 16) if m else None


def _lista(nomes) -> str:
    s = sorted(nomes)
    return ", ".join(s[:LISTA_MAX]) + (f" … (+{len(s) - LISTA_MAX})" if len(s) > LISTA_MAX else "") if s else "(nenhum)"


def segmento_de(nome: str) -> str:
    return nome[2:-9]


def consultar(idx: Indice, alvo: str, segmento: str | None = None, corpo: bool = True) -> str:
    """O C de f_<SEG>_<ENDEREÇO> (alvo: o nome da função ou o endereço, em todos os segmentos que o têm), com quem a
    chama, direto e por dw3_call, e o que ela chama."""
    alvo = alvo.strip()
    end = _endereco(alvo)
    if end is not None:
        nomes = idx.por_endereco.get(end, [])
    elif alvo in idx.funcoes:
        nomes = [alvo]
    else:
        return f"ERRO: {alvo} não é um endereço (0x800A387C) nem o nome de uma função gerada (f_SEG_800A387C)\n"
    if segmento:
        nomes = [n for n in nomes if segmento_de(n).lower() == segmento.lower()]
    if not nomes:
        ind = idx.chamadores_indiretos.get(end, set()) if end is not None else set()
        texto = f"ERRO: nenhuma função gerada começa em {alvo}" + (f" no segmento {segmento}" if segmento else "") + "\n"
        if ind:
            texto += f"chamam o endereço por dw3_call: {_lista(ind)}\n"
        return texto
    partes = []
    for n in sorted(nomes):
        arq, a, b = idx.funcoes.get(n, ("?", 0, 0))
        e = int(n.rsplit("_", 1)[1], 16)
        cab = [f"== {n}  ({arq}, linhas {a + 1}-{b + 1})",
               f"chamada por (direto): {_lista(idx.chamadores.get(n, set()))}",
               f"chamada por (dw3_call 0x{e:08X}): {_lista(idx.chamadores_indiretos.get(e, set()))}",
               f"chama (direto): {_lista(idx.chama.get(n, set()))}",
               f"chama (dw3_call): {_lista(f'0x{x:08X}' for x in idx.indiretas.get(n, set()))}"]
        partes.append("\n".join(cab) + "\n" + (idx.corpo(n) if corpo and n in idx.funcoes else ""))
    return "\n".join(partes)

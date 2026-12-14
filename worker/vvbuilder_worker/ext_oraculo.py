"""O oráculo de projeto como extensão do worker (extensoes.py): o motor não o importa, ele se registra.

É a primeira extensão que usa os pontos do motor de ponta a ponta: a seção `oraculo` do vvbuilder.json, a rota /oraculo do
portão, o MCP oraculo no passo cujo projeto o tem no ar, a conta do passo no resultado, o esquecer, o recolher e o estado
para a carga. As rotas (oraculo_servico.py) rodam no serviço do projeto (servico_projeto.py), que o motor sobe sem saber
o que há nele; o plano é o oráculo sair do motor para a ferramenta `re` (o kit de PS1 a estende), com este mesmo registro.
"""

from __future__ import annotations

import os

from . import extensoes, preparo, servico_projeto

SERVIDOR = {
    "command": "python3",
    "args": ["-P", "-s", "-m", "vvbuilder_worker.oraculo_mcp"],
    "env": {"PYTHONPATH": os.environ.get("PYTHONPATH") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))},
    "lugar": "ferramentas",
    "repassar": ["VVBUILDER_ORACULO_URL"],
    # Do projeto (do_projeto): liga porque o projeto o declara, e o núcleo nunca o tira por ocioso (nucleo_mcp.py).
    "do_projeto": True,
    # Liga sozinho no passo cujo projeto tem oráculo no ar (oraculo.py), para qualquer modelo e fora do modo de
    # investigação: nada sai da máquina, o serviço só responde com o Ghidra e o jogo do próprio projeto.
    "padrao": False,
    "todos": True,
    "nota": ("MCP oraculo (ligado neste passo): o serviço do projeto com o Ghidra já analisado e o jogo, fora do seu "
             "sandbox. Para decompilar, ver xrefs ou rodar o jogo, use primeiro as ferramentas dele; rode o analyzeHeadless "
             "ou o emulador aqui só se o oráculo falhar (cada abertura leva minutos e memória). ghidra(modo, alvo, n): "
             "decompilar, desmontar, xrefs ou simbolos (alvo: endereço 0x80012345, nome de função ou filtro com *); sem "
             "programa, responde o executável principal e os overlays que cobrem o endereço, cada um com o nome dele. "
             "recomp(alvo, segmento): o C gerado da recompilação para f_<SEG>_<ENDEREÇO>, com quem a chama e o que ela "
             "chama (quando o projeto liga oraculo.recomp). "
             "rodar_jogo(state, quadros, lua, ler, capturar, salvar): a partir de um save state do caderno do item (ou do "
             "boot, sem state), roda os quadros (Vsync, sem limitador), executa o seu trecho Lua antes (pode definir "
             "vvQuadro(n), chamada a cada quadro, para mandar a entrada do controle), e no último quadro lê as regiões da "
             "RAM pedidas ({endereco, tamanho}, até 64 KB), captura a tela como PNG na pasta do job e, com salvar, grava "
             "um save state novo no caderno do item. Cada chamada é independente: nada do que uma faz muda outra."),
}

# O índice do código (codigo.py, codigo_mcp.py): liga pelo mecanismo "codigo", para qualquer modelo. Com o python de
# /opt/codigo, que tem o tree-sitter e as gramáticas; sem ele, o python da imagem e as expressões do mapa.

# Esteira nova explorador: a ferramenta explorar (oraculo_explorar.py) entra na lista do MCP.
EXPLORAR = (" explorar(state, ler, sequencias): até 8 sequências de botões (tocar ou segurar por N quadros) a partir do "
            "mesmo save state, cada uma comparada com a rodada sem entrada: os bytes da RAM e quanto da tela mudou. Use "
            "antes de mais uma tentativa às cegas para achar a entrada certa.")

SERVIDOR["atalho"] = ("Neste passo há o MCP oraculo, do projeto: para a função da recompilação use recomp(alvo), em vez de "
                      "abrir o C gerado no build-cache; para o binário, ghidra(modo, alvo); para ver o jogo, rodar_jogo. A "
                      "nota dele, no fim, diz como.")

CAMPOS = {"ghidra": ("preparo", "pasta", "projeto", "programa"), "emulador": ("bios", "iso"), "recomp": ("preparo", "gerado")}


def validar(oraculo, arquivo: str) -> dict:
    """A seção `oraculo` do vvbuilder.json. recomp: o C gerado de uma recompilação estática, no preparo
    (oraculo_recomp.py): "gerado" é o glob da pasta."""
    if not isinstance(oraculo, dict) or not oraculo or set(oraculo) - set(CAMPOS):
        raise ValueError(f"{arquivo}: oraculo deve ter ghidra, emulador e/ou recomp")
    for parte, chaves in CAMPOS.items():
        v = oraculo.get(parte)
        if v is None:
            continue
        # "pasta": "" é a raiz do preparo (o exemplo de vvpost/docs/vvbuilder-json.md); os outros campos não ficam vazios.
        if not isinstance(v, dict) or set(v) - set(chaves) or not all(
                isinstance(x, str) and (x or k == "pasta") and not x.startswith("/") and ".." not in x for k, x in v.items()):
            raise ValueError(f"{arquivo}: oraculo.{parte} aceita {', '.join(chaves)}, como textos relativos (só a pasta pode ser vazia)")
    if "ghidra" in oraculo and not oraculo["ghidra"].get("projeto"):
        raise ValueError(f"{arquivo}: oraculo.ghidra.projeto é o nome do projeto do Ghidra (o .gpr)")
    if "emulador" in oraculo and not (oraculo["emulador"].get("bios") and oraculo["emulador"].get("iso")):
        raise ValueError(f"{arquivo}: oraculo.emulador precisa de bios e iso (arquivos da entrada)")
    if "recomp" in oraculo and not (oraculo["recomp"].get("preparo") and oraculo["recomp"].get("gerado")):
        raise ValueError(f"{arquivo}: oraculo.recomp precisa de preparo e gerado (o glob da pasta do C gerado)")
    return oraculo


def config(inner: dict) -> dict | None:
    """A seção oraculo da principal, como o preparo a leu (preparo.garantir, em "extras")."""
    return ((inner.get("_preparo") or {}).get("extras") or {}).get("oraculo")


def versao(cfg: dict, repo: str) -> str:
    """A geração do preparo do Ghidra: um preparo novo recria o serviço."""
    g = ((cfg.get("oraculo") or {}).get("ghidra") or {}).get("preparo") or "ghidra"
    link = os.path.join(servico_projeto.DATA, preparo.sub_pronto(repo), g)
    return os.readlink(link) if os.path.islink(link) else ""


def antes(task: dict, inner: dict, log) -> bool:
    """De pé antes do passo de agente, e o MCP oraculo entra na lista dele."""
    if (task.get("step") in preparo.PASSOS_AGENTE and inner.get("_preparo") and config(inner)
            and servico_projeto.garantir(task, servico_projeto.config(inner), log)):
        inner["_oraculo"] = True
        return True
    return False


def no_passo(task: dict) -> dict:
    if not task.get("_oraculo"):
        return {}
    if task.get("explorador"):
        return {"oraculo": {**SERVIDOR, "args": [*SERVIDOR["args"], "--explorador"], "nota": SERVIDOR["nota"] + EXPLORAR}}
    return {"oraculo": SERVIDOR}


def depois(task: dict, inner: dict, result, log):
    if not (task.get("job") or {}).get("id"):
        return result
    conta = servico_projeto.resumo_do_job(int(task["job"]["id"]))
    if conta is not None:
        conta = {"ghidra": 0, "rodar": 0, **conta}
    if conta is None and inner.get("_oraculo"):
        # Ligado e sem nenhuma consulta: também vai no resultado, para o painel e o jobs.csv contarem os passos que o ignoraram.
        conta = {"ghidra": 0, "rodar": 0, "segundos": 0.0}
    if conta and isinstance(result, dict):
        log(f"[oraculo] neste passo: {conta['ghidra']} consulta(s) ao Ghidra, {conta.get('recomp', 0)} ao C da recomp e "
            f"{conta['rodar']} ao jogo, {conta['segundos']:g} s no oráculo")
        result = {**result, "oraculo": conta}
    return result


def atender(job: int, rota: str, corpo: bytes, _metodo: str):
    return servico_projeto.atender(job, rota, corpo)


# Sempre registrado: com VVBUILDER_ORACULO=0, servico_projeto.garantir não sobe o serviço e o MCP não entra. O esquecer,
# o recolher e o estado do serviço são do motor (main.py), não desta extensão.
extensoes.catalogo["oraculo"] = SERVIDOR
extensoes.secoes["oraculo"] = validar
extensoes.rotas["oraculo"] = atender
extensoes.ambiente["VVBUILDER_ORACULO_URL"] = "oraculo"
extensoes.antes_do_passo.append(antes)
extensoes.mcps_do_passo.append(no_passo)
extensoes.depois_do_passo.append(depois)
extensoes.servico_config["oraculo"] = config
extensoes.servico_modulos.append(("vvbuilder_worker.oraculo_servico", extensoes.importando))
extensoes.servico_rotas.update({"ghidra": {}, "recomp": {}, "rodar": {},
                                "explorar": {"exige": "explorador",
                                             "recusa": "o explorador não está ligado neste projeto (esteira nova explorador)"}})
extensoes.servico_versao.append(versao)

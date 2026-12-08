"""Os MCPs externos: servidores MCP além do VVPost que o agente recebe no modo de investigação, cada um restrito a uma
família de modelos.

O modo de investigação (o mecanismo "investigacao", mecanismos.py) liga de propósito, para uma tarefa difícil: no job
criado no painel, nas regras do repositório ou numa rodada do benchmark. Fora dele, nenhum servidor daqui entra.

O catálogo traz os conhecidos, com o comando que a imagem do worker instala; o primeiro é o REA (Reverse Engineer
Anything, github.com/morluto/rea): análise de binários, aplicações e bundles de JavaScript, para o agente entender
como um programa de fora funciona antes de mexer no código que fala com ele. Um servidor do catálogo só entra no passo
quando o modelo da execução é de uma família liberada para ele (`modelos`, prefixo de um trecho do nome do modelo:
"deepseek" casa com "deepseek/deepseek-flash" e "deepseek-v4-pro[1m]"); o REA fica só com o DeepSeek, e a visão vale para todos.

VVBUILDER_MCPS escolhe quais sobem no worker:

    (não definido)   os do catálogo cujo comando a imagem tem, menos os desligados por padrão (a visão)
    "" ou "nenhum"   nenhum
    "rea,outro"      só esses, do catálogo (e só se a imagem tem o comando)
    {"nome": {...}}  JSON: os do catálogo com esses nomes, mudados por cima, e servidores novos
                     ({"command", "args", "env"}), sempre só para o DeepSeek

O sandbox não tem internet: o servidor precisa estar na imagem e trabalhar sem rede. A exceção é a visão (visao_mcp.py):
ela fala só com o portão do worker, que chama o modelo de visão com a chave dele (visao.py). Fica desligada por padrão:
entra com "visao" no VVBUILDER_MCPS ou no projeto com modelo_visao (projetos.py), por do_passo.
"""

from __future__ import annotations

import json
import os
import re
import shutil

# O kit de PS1 é opcional na imagem do worker (KIT_PS1 no worker/Dockerfile): sem ele, a nota do REA não fala
# de ferramentas que a máquina não tem.
KIT_PS1 = os.path.exists("/opt/pcsx-redux/bin/pcsx-redux")


def _nota_rea(kit_ps1: bool) -> str:
    """A nota do MCP rea; com o kit de PS1 na imagem, o que o agente não descobre sozinho (o kit fica fora do MCP, no shell)."""
    nota = "MCP rea (Reverse Engineer Anything): análise de binários, aplicações e firmware."
    if not kit_ps1:
        return nota
    return (nota + " Para ROM de PlayStation 1, "
            "há também, pelo shell ou, quando ele não as tem, pelo MCP kit: dumpsxiso/mkpsxiso (extrai e remonta BIN/CUE com setores XA), bchunk, 7z e "
            "xorriso (ISO 9660), mips-linux-gnu-objdump (-b binary -m mips:3000 -EL), spimdisasm, splat e m2c "
            "(desmontagem, divisão do binário e MIPS para C) e o Ghidra headless (analyzeHeadless, com o carregador "
            "de PS-X EXE e BIOS do ghidra_psx_ldr). Para rodar o jogo, o emulador PCSX-Redux sem tela: pcsx-redux -no-ui -bios "
            "<BIOS da entrada> -iso <.cue da entrada> -run -exec \"dofile('script.lua')\", e no Lua PCSX.getMemPtr() "
            "(RAM), PCSX.GPU.takeScreenShot() (frame), PCSX.Events.createEventListener('GPU::Vsync', f) e PCSX.quit(). "
            "Ele roda sem limitador de quadros (milhares de quadros em segundos; o jogo vê o mesmo tempo emulado): conte "
            "o tempo do jogo em Vsync, nunca em segundos do relógio. Para não refazer o boot a cada tentativa, grave um "
            "save state na cena que importa (Support.File.open('/caderno/states/cena.sstate', 'TRUNCATE'):writeMoveSlice("
            "PCSX.createSaveState())) e volte a ele com PCSX.loadSaveState(Support.File.open('/caderno/states/cena.sstate')). "
            "Use o caderno do item que o prompt indica (passa para a próxima tentativa); sem caderno, /tmp, que some no "
            "fim do passo. O save state tem a RAM do jogo, então fica fora do repositório, como a ROM. "
            "O REA lê o Ghidra pelo GHIDRA_INSTALL_DIR. Para a evidência em vídeo: ps1-gravar jogo --bios <BIOS> --iso <.cue> "
            "--frames 300 --cada 2 [--pular N] [--lua navegar.lua] --saida evidencias/midia/cena.mp4 (ou .gif, .webm), "
            "ps1-gravar pngs <pasta> --saida evidencias/midia/x.gif, e ps1-gravar lado-a-lado a.mp4 b.mp4 --saida "
            "evidencias/midia/multiplayer.mp4 para as duas instâncias numa tela só. O que fica em evidencias/midia/ vai "
            "para o painel, nunca para o repositório.")


# Os modelos que podem usar um MCP externo quando a entrada não diz.
MODELOS_PADRAO = ("deepseek",)

# Esquema compacto de entrada e nenhum de saída: o catálogo inteiro do REA vai em todo turno nas CLIs que não adiam as
# ferramentas do MCP (docs/client-configuration.md do REA); o servidor valida a entrada completa do mesmo jeito. A saída
# só aceita "full" ou "off": com "compact", o rea sai na partida (REA configuration is invalid), sem responder.
CATALOGO: dict[str, dict] = {
    "rea": {
        "command": "rea",
        "args": ["mcp"],
        "env": {"REA_MCP_INPUT_SCHEMA_PROFILE": "compact", "REA_MCP_OUTPUT_SCHEMA_PROFILE": "off"},
        "lugar": "ferramentas",
        "modelos": MODELOS_PADRAO,
        "nota": _nota_rea(KIT_PS1),
    },
    "visao": {
        "command": "python3",
        "args": ["-P", "-s", "-m", "vvbuilder_worker.visao_mcp"],
        # Pela ponte (ponte_mcp.py), o servidor recebe só o ambiente que pede: sem o PYTHONPATH, o -P não acha o pacote.
        "env": {"PYTHONPATH": os.environ.get("PYTHONPATH") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))},
        "lugar": "ferramentas",
        # Qualquer modelo: o projeto que tem modelo_visao liga (do_passo), e o modelo de visão é outro, pelo portão. Só com
        # o DeepSeek, a conferência visual do vídeo (job 530, 10/11, Revisor Nemotron) "aprovou" sem ver nenhum quadro.
        "todos": True,
        "padrao": False,
        "do_projeto": True,
        "nota": ("MCP visao: ver_frame(caminho, pergunta) descreve um frame PNG salvo na pasta do job (até 640x480, com um teto "
                 "de chamadas por passo e custo no projeto): que tela é, o texto visível, o cursor e se o jogador está num mapa. Use só "
                 "para navegar (abertura, menus, criação do personagem) e confirmar uma cena; os dados de verdade vêm da RAM e "
                 "dos hashes de frame. Exemplo no Lua do PCSX-Redux: depois de mandar a entrada do controle, espere alguns "
                 "Vsync, salve o frame de PCSX.GPU.takeScreenShot() como PNG na pasta do job, chame ver_frame com a pergunta "
                 "(\"o cursor está em New Game?\") e decida a próxima entrada pela resposta."),
    },
}

CATALOGO["oraculo"] = {
    "command": "python3",
    "args": ["-P", "-s", "-m", "vvbuilder_worker.oraculo_mcp"],
    "env": {"PYTHONPATH": os.environ.get("PYTHONPATH") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))},
    "lugar": "ferramentas",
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
CATALOGO["codigo"] = {
    "command": "/opt/codigo/bin/python" if os.path.exists("/opt/codigo/bin/python") else "python3",
    "args": ["-P", "-s", "-m", "vvbuilder_worker.codigo_mcp"],
    "lugar": "ferramentas",
    "env": {"PYTHONPATH": os.environ.get("PYTHONPATH") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))},
    "padrao": False,
    "todos": True,
    "nota": ("MCP codigo (ligado neste passo): para se achar no repositório, prefira as ferramentas dele a listar pastas e "
             "abrir arquivo por arquivo. buscar_codigo(consulta) traz os trechos mais parecidos pelo sentido e pelas "
             "palavras, com caminho:linhas (o índice é o do commit do job); simbolos(caminho ou filtro) lista as "
             "definições com as linhas; definicao(nome) mostra onde um nome é definido; referencias(nome) lista quem o "
             "usa. Os três últimos leem a pasta como está agora. Abra só o trecho que interessa (as linhas da resposta)."),
}

# Os testes durante a edição (verificar_mcp.py): liga pelo mecanismo "verificar", no Coder e no Fixer, para qualquer modelo.
# O comando roda os testes no sandbox, então a chamada pode levar minutos: timeout_s vai para a CLI que tem teto por
# ferramenta (o Codex espera 60 s por padrão).
CATALOGO["verificar"] = {
    "command": "python3",
    "args": ["-P", "-s", "-m", "vvbuilder_worker.verificar_mcp"],
    "lugar": "ferramentas",
    "env": {"PYTHONPATH": os.environ.get("PYTHONPATH") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))},
    "padrao": False,
    "todos": True,
    "timeout_s": 600,
    "nota": ("MCP verificar (ligado neste passo): depois de cada mudança que pode quebrar algo, chame verificar() em vez de "
             "esperar os gates. Ele roda os grupos de teste do vvbuilder.json ligados aos arquivos que você mudou e confere "
             "a forma do código (tamanho e mapa), e devolve passou ou falhou com o fim da saída. grupos() lista os grupos; "
             "verificar(grupos=[...]) roda os que você nomear, verificar(tudo=true) a suíte inteira, uma vez, no fim. O que "
             "precisa do Postgres dos gates fica de fora, com o aviso. Os gates rodam tudo de novo depois do passo."),
}
VERIFICAR_PASSOS = ("code", "fix")

# O navegador no loop (navegador_mcp.py, navegador.mjs): liga pelo mecanismo "navegador", no Coder, no Fixer e no
# Revisor, para qualquer modelo. subir_app espera a saúde da aplicação (até o startTimeoutSeconds do vvbuilder.json).
CATALOGO["navegador"] = {
    "command": "python3",
    "args": ["-P", "-s", "-m", "vvbuilder_worker.navegador_mcp"],
    "lugar": "ferramentas",
    "env": {"PYTHONPATH": os.environ.get("PYTHONPATH") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))},
    "padrao": False,
    "todos": True,
    "timeout_s": 300,
    "nota": ("MCP navegador (ligado neste passo): para ver a mudança de tela funcionando, suba a aplicação com subir_app() e "
             "use-a num navegador: abrir(caminho), clicar(seletor), preencher(seletor, valor), teclar(tecla), ler(seletor) "
             "e esperar(seletor) devolvem a página como árvore de acessibilidade; avisos() traz os erros do console e as "
             "requests que falharam; tela(nome) salva o PNG em .vvbuilder/navegador/. Confira o fluxo que o item pede antes "
             "de terminar; depois de mudar o servidor, chame subir_app() de novo."),
}
NAVEGADOR_PASSOS = ("code", "fix", "critique")

# O kit de shell da máquina (kit_mcp.py): o contêiner do agente não tem as ferramentas que só a imagem do worker tem, e o
# agente as usa por aqui (decisão 1, vvpost/docs/decisoes), em qualquer repositório e para qualquer modelo. O núcleo tira
# do repositório em que ele não é chamado (nucleo_mcp.py, mcp_desligados).
CATALOGO["kit"] = {
    "command": "python3",
    "args": ["-P", "-s", "-m", "vvbuilder_worker.kit_mcp"],
    "lugar": "ferramentas",
    "env": {"PYTHONPATH": os.environ.get("PYTHONPATH") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))},
    "padrao": False,
    "todos": True,
    "timeout_s": 900,
    "nota": ("MCP kit (ligado neste passo): ferramentas de binário, imagem de disco, desmontagem, emulação e vídeo que não "
             "estão no seu shell (ferramentas() lista as desta máquina). Rode cada uma com executar(ferramenta, argumentos), "
             "na pasta do job, e leia o que ela gravar ali. Sem shell no meio: para um script, grave o arquivo antes e "
             "passe o caminho."),
}

# O canal do job (canal_mcp.py; orchestrator/app/canal.py, decisão 2): liga pelo mecanismo "canal", em todo passo de agente.
CATALOGO["canal"] = {
    "command": "python3",
    "args": ["-P", "-s", "-m", "vvbuilder_worker.canal_mcp"],
    "lugar": "ferramentas",
    "env": {"PYTHONPATH": os.environ.get("PYTHONPATH") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))},
    "padrao": False,
    "todos": True,
    # A pergunta com espera (canal_perguntar) segura a chamada até 10 minutos.
    "timeout_s": 660,
    "nota": ("MCP canal (ligado neste passo): o canal do job é onde os passos (Planner, Coder, gates, Revisor, Fixer) e as "
             "pessoas conversam, fora do repositório. canal_ler() traz as mensagens; canal_postar(texto, para, tipo, anexos) "
             "escreve, e anexos são caminhos na pasta do job (uma captura, um log, um GIF), que sobem pelo sha256 sem entrar "
             "no git; canal_responder(id, texto, estado) responde uma pergunta ou um achado (resolvida, contestada); "
             "canal_anexo(sha256, destino) baixa um anexo para a pasta; canal_perguntar(para, texto) pergunta a outro papel "
             "(planner, coder, fixer, revisor) e espera a resposta, até 10 minutos, quando ela destrava o seu trabalho: na "
             "dúvida sobre o que o plano pede ou o que um achado quis dizer, pergunte em vez de adivinhar. Deixe no canal o que o próximo passo precisa saber e "
             "não cabe no código: uma pergunta, uma descoberta, a prova de uma tela."),
}

# A leitura da web pelo portão (web_mcp.py, web.py): liga pelo mecanismo "web", em todo passo de agente.
CATALOGO["web"] = {
    "command": "python3",
    "args": ["-P", "-s", "-m", "vvbuilder_worker.web_mcp"],
    "lugar": "ferramentas",
    # Não lê nada do job (só o portão): um servidor pode atender N jobs, se o núcleo achar que vale (nucleo_mcp.py).
    "compartilhavel": True,
    "env": {"PYTHONPATH": os.environ.get("PYTHONPATH") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))},
    "padrao": False,
    "todos": True,
    "timeout_s": 90,
    "nota": ("MCP web (ligado neste passo): o sandbox não tem internet, mas você pode buscar_web(consulta) e "
             "ler_pagina(url), que leem pelo portão do worker: só leitura, só endereços públicos, texto limpo. Use para "
             "documentação de biblioteca, mensagem de erro e changelog que o repositório não tem; não ponha segredo na URL."),
}

# Mídia na pasta do job (midia_mcp.py): liga pelo mecanismo "midia", para qualquer modelo, em todo passo de agente. Só mede
# e recorta (ffmpeg, tesseract, faster-whisper, Piper); nada aqui sabe o que é um vídeo bom. As ferramentas vêm da camada
# kit-video da imagem do worker; sem elas, cada chamada diz o que falta.
CATALOGO["midia"] = {
    "command": "python3",
    "args": ["-P", "-s", "-m", "vvbuilder_worker.midia_mcp"],
    "lugar": "ferramentas",
    "env": {"PYTHONPATH": os.environ.get("PYTHONPATH") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))},
    "padrao": False,
    "todos": True,
    "timeout_s": 600,
    "nota": ("MCP midia (ligado neste passo): você não vê nem ouve o vídeo, então meça. inspecionar(arquivo, detalhes=true) traz "
             "duração, resolução, fps, trechos pretos, congelados e em silêncio, cortes por 10 s, movimento médio e loudness; "
             "quadros(arquivo, instantes) salva PNGs para o ver_frame do MCP visao e para ocr(quadro); transcrever(arquivo) "
             "devolve a fala com tempos; falar(texto, saida) gera a narração offline da prévia; previa(entrada, saida) faz a "
             "cópia 540p em segundos. Confira a prévia antes do render final, e o render final antes de entregar."),
}

# Voz e música pelo portão (audio_mcp.py, audio.py): liga pelo mecanismo "audio", para qualquer modelo. O sandbox não tem
# internet: a rota /audio do portão chama a ElevenLabs e o Suno com as chaves do worker, e o arquivo volta para a pasta do job.
CATALOGO["audio"] = {
    "command": "python3",
    "args": ["-P", "-s", "-m", "vvbuilder_worker.audio_mcp"],
    "lugar": "ferramentas",
    "env": {"PYTHONPATH": os.environ.get("PYTHONPATH") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))},
    "padrao": False,
    "todos": True,
    "timeout_s": 600,
    "nota": ("MCP audio (ligado neste passo): voz e música de verdade, pelo portão, com custo no projeto e teto por passo. "
             "vozes() lista as vozes disponíveis; voz(texto, saida, voz) gera a narração (ElevenLabs) num .mp3 da pasta do job; "
             "musica(descricao, saida, duracao_s, instrumental) gera a trilha (Suno) num .mp3. Gere a voz final só com o roteiro "
             "aprovado, uma vez por cena, e guarde o arquivo: cada chamada custa. Para a prévia, use falar do MCP midia."),
}

# O ambiente do projeto de uma instância do SWE-bench (ambiente_mcp.py, ambiente_swe.py): liga sozinho no job do SWE-bench.
CATALOGO["ambiente"] = {
    "command": "python3",
    "args": ["-P", "-s", "-m", "vvbuilder_worker.ambiente_mcp"],
    "lugar": "ferramentas",
    "do_projeto": True,
    "env": {"PYTHONPATH": os.environ.get("PYTHONPATH") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))},
    "padrao": False,
    "todos": True,
    "timeout_s": 5400,
    "nota": ("MCP ambiente (ligado neste passo): o sandbox não tem as dependências deste projeto, mas rodar_no_ambiente(comando) "
             "roda o comando no ambiente certo dele (/testbed, conda testbed), com as suas mudanças atuais aplicadas, num "
             "contêiner novo a cada chamada. Use para reproduzir o problema antes de mudar o código e para rodar os testes "
             "do que você mudou. O /testbed só existe lá dentro: mude o código no diretório atual. Se a resposta disser que "
             "ainda está rodando, chame aguardar_ambiente(id) em vez de rodar de novo (a primeira chamada baixa a imagem)."),
}

# O que o servidor recebe do ambiente do worker: os clientes MCP não repassam o ambiente inteiro.
AMBIENTE = ("PATH", "HOME", "NODE_EXTRA_CA_CERTS", "TMPDIR", "GHIDRA_INSTALL_DIR", "JAVA_HOME", "VVBUILDER_VISAO_URL",
            "VVBUILDER_VISAO_RAIZ", "VVBUILDER_ORACULO_URL", "VVBUILDER_CODIGO_URL", "VVBUILDER_WEB_URL",
            "VVBUILDER_AMBIENTE_URL", "VVBUILDER_AUDIO_URL")

# O nome do MCP do VVPost: nenhum externo o substitui.
RESERVADOS = ("vvpost",)

# Onde cada MCP roda (vvpost/docs/isolamento.md). Nenhum roda onde o agente roda: o contêiner do agente só tem o
# repositório, os runtimes do projeto e a CLI, e alcança cada MCP pela ponte (ponte_mcp.py). Todo servidor do catálogo
# diz o lugar dele; o VVPost e os que vêm do VVBUILDER_MCPS em JSON ficam no contêiner de ferramentas do job (a imagem
# do worker, sem segredo nenhum). Um MCP que precise de um segredo do worker é outra decisão, com o lugar novo aqui.
LUGARES = ("ferramentas",)
NOME = re.compile(r"[A-Za-z0-9_-]{1,40}")


def configurados(valor: str | None = None) -> dict[str, dict]:
    """Os servidores que o worker oferece, pelo VVBUILDER_MCPS (ou valor), antes do filtro por modelo."""
    valor = os.environ.get("VVBUILDER_MCPS") if valor is None else valor
    if valor is None:
        return {nome: s for nome, s in CATALOGO.items() if s.get("padrao", True) and shutil.which(s["command"])}
    valor = valor.strip()
    if valor in ("", "nenhum"):
        return {}
    if valor.startswith("{"):
        try:
            pedidos = json.loads(valor)
        except ValueError:
            return {}
        out = {}
        for nome, s in (pedidos if isinstance(pedidos, dict) else {}).items():
            # A família de modelos não vem do ambiente: um servidor novo fica só com o DeepSeek.
            s = {**CATALOGO.get(nome, {}), **{k: v for k, v in (s if isinstance(s, dict) else {}).items() if k != "modelos"}}
            # O nome vira chave da configuração das CLIs (TOML no Codex): letras, números, - e _.
            if nome not in RESERVADOS and NOME.fullmatch(nome) and isinstance(s.get("command"), str) and s["command"]:
                out[nome] = s
        return out
    return {nome: CATALOGO[nome] for nome in (n.strip() for n in valor.split(",")) if nome in CATALOGO and shutil.which(CATALOGO[nome]["command"])}


def do_passo(task: dict, valor: str | None = None) -> dict[str, dict]:
    """Os servidores do passo: os do worker (configurados) e a visão, quando o projeto do job tem modelo_visao."""
    out = configurados(valor)
    if (task.get("projeto") or {}).get("modelo_visao") and "visao" not in out:
        out["visao"] = CATALOGO["visao"]
    if task.get("_oraculo"):
        out["oraculo"] = CATALOGO["oraculo"]
        if task.get("explorador"):
            # Esteira nova explorador: a ferramenta explorar (oraculo_explorar.py) entra na lista do MCP.
            o = CATALOGO["oraculo"]
            out["oraculo"] = {**o, "args": [*o["args"], "--explorador"],
                              "nota": o["nota"] + (" explorar(state, ler, sequencias): até 8 sequências de botões (tocar ou "
                                                   "segurar por N quadros) a partir do mesmo save state, cada uma comparada com a "
                                                   "rodada sem entrada: os bytes da RAM e quanto da tela mudou. Use antes de mais "
                                                   "uma tentativa às cegas para achar a entrada certa.")}
    if (task.get("mecanismos") or {}).get("codigo"):
        raiz = _raiz(task)
        out["codigo"] = {**CATALOGO["codigo"], "env": {**CATALOGO["codigo"]["env"], **({"VVBUILDER_CODIGO_RAIZ": raiz} if raiz else {})}}
    if (task.get("mecanismos") or {}).get("verificar") and task.get("step") in VERIFICAR_PASSOS:
        raiz = _raiz(task)
        out["verificar"] = {**CATALOGO["verificar"], "env": {**CATALOGO["verificar"]["env"], **({"VVBUILDER_VERIFICAR_RAIZ": raiz} if raiz else {})}}
    if task.get("_agente_remoto") and _kit_na_maquina():
        out["kit"] = {**CATALOGO["kit"], "env": {**CATALOGO["kit"]["env"], **({"VVBUILDER_KIT_RAIZ": raiz} if (raiz := _raiz(task)) else {})}}
    if (task.get("mecanismos") or {}).get("web"):
        out["web"] = CATALOGO["web"]
    if (task.get("mecanismos") or {}).get("canal"):
        raiz = _raiz(task)
        out["canal"] = {**CATALOGO["canal"], "env": {**CATALOGO["canal"]["env"], **({"VVBUILDER_CANAL_RAIZ": raiz} if raiz else {})}}
    if (task.get("mecanismos") or {}).get("midia"):
        raiz = _raiz(task)
        out["midia"] = {**CATALOGO["midia"], "env": {**CATALOGO["midia"]["env"], **({"VVBUILDER_MIDIA_RAIZ": raiz} if raiz else {})}}
    if (task.get("mecanismos") or {}).get("audio"):
        raiz = _raiz(task)
        out["audio"] = {**CATALOGO["audio"], "env": {**CATALOGO["audio"]["env"], **({"VVBUILDER_AUDIO_RAIZ": raiz} if raiz else {})}}
    if ((task.get("repo") or {}).get("swe") or {}).get("instancia"):
        out["ambiente"] = CATALOGO["ambiente"]
    # Os que o núcleo achou ociosos neste repositório (nucleo_mcp.py no orquestrador) ficam sob demanda: o catálogo fica
    # fora do contexto e o agente o abre pela ponte quando o item pede (enxuto_mcp.SobDemanda). Sem o mecanismo, saem.
    from . import mecanismos
    sob_demanda = mecanismos.ligado(task, "sob_demanda")
    for nome in task.get("mcp_desligados") or []:
        if nome not in out:
            continue
        if not sob_demanda:
            out.pop(nome)
            continue
        nota = (f"MCP {nome} sob demanda: as ferramentas dele ficam fora da lista para não custar em cada turno. Se o item "
                f"pedir, {nome}.ferramentas(filtro) lista, descrever_ferramenta(nome) traz o esquema e chamar(nome, "
                f"argumentos) roda.")
        out[nome] = {**out[nome], "sob_demanda": True,
                     "nota": f"{nota} {out[nome]['nota']}" if isinstance(out[nome].get("nota"), str) else nota}
    # Os que o núcleo pôs no serviço do projeto (um para N jobs): o worker já os registrou lá (oraculo.servir).
    servico = task.get("_servico") if isinstance(task.get("_servico"), dict) else None
    for nome in (servico or {}).get("mcps") or []:
        if nome in out:
            out[nome] = {**out[nome], "servico": {k: servico[k] for k in ("host", "porta", "token")}}
    if (task.get("mecanismos") or {}).get("navegador") and str(task.get("step") or "").split("-")[0] in NAVEGADOR_PASSOS:
        raiz = _raiz(task)
        out["navegador"] = {**CATALOGO["navegador"], "env": {**CATALOGO["navegador"]["env"], **({"VVBUILDER_NAVEGADOR_RAIZ": raiz} if raiz else {})}}
    from . import mecanismos
    if not mecanismos.ligado(task, "enxuto_ponte"):  # o tools/list grande passa inteiro pela ponte (enxuto_mcp.py)
        out = {nome: {**s, "enxuto": False} for nome, s in out.items()}
    return out


def _kit_na_maquina() -> bool:
    from . import kit_mcp
    return bool(kit_mcp.disponiveis())


def _raiz(task: dict) -> str | None:
    """A pasta em que o agente trabalha: a do job, ou a cópia do Revisor em paralelo (paralelo.py)."""
    if task.get("_pasta"):
        return task["_pasta"]
    job = task.get("job")
    if isinstance(job, dict) and job.get("id") is not None:
        return os.path.join(os.environ.get("WORKER_DATA", "/data"), "work", f"job-{job['id']}", "repo")
    return None


def liberado(servidor: dict, model: str | None) -> bool:
    """O modelo pode usar o servidor? Sem modelo (o padrão da CLI), não: a CLI não diz qual roda."""
    if servidor.get("todos"):
        return True
    if not model:
        return False
    trechos = [t for t in model.lower().replace(":", "/").split("/") if t]
    familias = [f.lower() for f in (servidor.get("modelos") or MODELOS_PADRAO)]
    return any(t.startswith(f) for t in trechos for f in familias)


def para(model: str | None, servidores: dict[str, dict] | None = None) -> dict[str, dict]:
    """Os servidores desta execução, como cada CLI recebe ({"command", "args", "env"}), só os liberados para o modelo."""
    servidores = configurados() if servidores is None else servidores
    base = {k: os.environ[k] for k in AMBIENTE if os.environ.get(k)}
    return {nome: {"command": s["command"], "args": [str(a) for a in s.get("args") or []],
                   "env": {**base, **{k: str(v) for k, v in (s.get("env") or {}).items()}},
                   **({"timeout_s": int(s["timeout_s"])} if s.get("timeout_s") else {}),
                   **({"servico": s["servico"]} if isinstance(s.get("servico"), dict) else {}),
                   **({"enxuto": False} if s.get("enxuto") is False else {}),
                   **({"sob_demanda": True} if s.get("sob_demanda") else {}),
                   **({"do_projeto": True} if s.get("do_projeto") else {})}
            for nome, s in servidores.items() if nome not in RESERVADOS and liberado(s, model)}


# O lembrete de uma linha no começo do prompt, para o MCP cuja nota fica no fim de um prompt longo e que o agente deixa
# de usar. DW3, 09/11: o oráculo voltou à lista e passou 59 execuções sem chamada (a nota ia por volta do caractere 57
# mil), enquanto o agente lia o C gerado no build-cache à mão, de 14 para 84 leituras por job.
ATALHOS = {
    "oraculo": ("Neste passo há o MCP oraculo, do projeto: para a função da recompilação use recomp(alvo), em vez de "
                "abrir o C gerado no build-cache; para o binário, ghidra(modo, alvo); para ver o jogo, rodar_jogo. A nota "
                "dele, no fim, diz como."),
}


def atalhos(nomes_: list[str] | set[str]) -> str:
    """As linhas que vão no começo do prompt, para os servidores desta execução que têm atalho, ou ""."""
    return "\n".join(ATALHOS[n] for n in sorted(nomes_) if n in ATALHOS)


def com_notas(prompt: str, completo: str | None, extras: dict, externos: dict) -> tuple[str, str | None]:
    """O prompt (e o completo do fix_delta) com as notas dos servidores no fim e os atalhos no começo."""
    if nota := notas(extras, externos):
        prompt, completo = f"{prompt}\n\n{nota}", f"{completo}\n\n{nota}" if completo else None
    if atalho := atalhos(extras):
        prompt, completo = f"{atalho}\n\n{prompt}", f"{atalho}\n\n{completo}" if completo else None
    return prompt, completo


def notas(nomes_: list[str] | set[str], servidores: dict[str, dict] | None = None) -> str:
    """O parágrafo do prompt sobre os servidores desta execução que trazem nota, ou "" (nenhum traz)."""
    servidores = configurados() if servidores is None else servidores
    textos = [servidores[n]["nota"] for n in sorted(nomes_) if isinstance((servidores.get(n) or {}).get("nota"), str)]
    return "\n\n".join(textos)


def lugar(servidor: dict) -> str:
    """O lugar do servidor; um lugar fora de LUGARES (o do agente, por exemplo) não existe."""
    valor = servidor.get("lugar") or LUGARES[0]
    if valor not in LUGARES:
        raise ValueError(f"MCP com lugar {valor!r}: os lugares são {', '.join(LUGARES)} (vvpost/docs/isolamento.md)")
    return valor


def nomes() -> set[str]:
    """Todos os nomes que um servidor externo pode ter tido, para limpar configuração de uma execução anterior."""
    return set(CATALOGO) | set(configurados())

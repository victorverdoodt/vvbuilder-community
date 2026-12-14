"""A ponte dos MCPs: o agente fala com cada servidor MCP sem ter o código dele (vvpost/docs/isolamento.md).

Com o contêiner do agente separado (agente_remoto.py), a CLI do agente não acha o mcp.js do VVPost, o REA nem os
módulos do worker: eles ficam no contêiner de ferramentas do job. A configuração que a CLI recebe troca cada servidor
por um cliente genérico de poucas linhas, passado inteiro no argumento do node (PONTE_JS), que abre uma conexão TCP com
a ponte, manda uma linha com o token do passo e o nome do servidor, e depois só copia bytes nos dois sentidos. Do lado
de cá, a ponte confere o token, sobe o servidor do catálogo com o comando, os argumentos e o ambiente de sempre e liga a
entrada e a saída dele à conexão. A conexão que fecha mata o servidor.

O token é novo a cada execução da CLI: a rede comum dos sandboxes (sem VVBUILDER_SANDBOX_ATTACH) não deixa o agente de
um job abrir o MCP de outro.

Cada servidor aberto deixa uma medida (partida, chamadas, bytes, memória, duração) em medidas(), que volta no resultado
do passo para o orquestrador decidir como organizar cada MCP (mcp_organizacao.py, no orquestrador).
"""

from __future__ import annotations

import hmac
import os
import secrets
import socket
import subprocess
import threading
import time
from typing import Callable

from . import enxuto_mcp

# O cliente que roda no contêiner do agente: só a biblioteca padrão do node, que toda CLI de agente já usa.
PONTE_JS = ("const n=require('net'),[h,p,c]=process.argv.slice(1),s=n.connect(+p,h,()=>{s.write(c+'\\n');"
            "process.stdin.pipe(s);s.pipe(process.stdout)});s.on('error',e=>{process.stderr.write('ponte: '+e.message+'\\n');"
            "process.exit(1)});s.on('close',()=>process.exit(0));process.stdin.on('end',()=>s.end())")

# O ambiente que o cliente MCP de cada CLI daria ao servidor, além do env do catálogo (o SDK do MCP repassa estes).
AMBIENTE_BASE = ("HOME", "LOGNAME", "PATH", "SHELL", "TERM", "USER")
CABECALHO_MAX = 512
ERRO_MAX = 2048

_medidas: list[dict] = []
_lock = threading.Lock()


def medidas(limpar: bool = True) -> list[dict]:
    with _lock:
        out = list(_medidas)
        if limpar:
            _medidas.clear()
    return out


def _memoria_kb(pid: int) -> int | None:
    """O pico de memória residente do processo (VmHWM), enquanto ele existe."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for linha in f:
                if linha.startswith("VmHWM:"):
                    return int(linha.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


class Ponte:
    """A ponte de uma execução da CLI: escuta numa porta livre até fechar().

    O servidor com "servico" ({"host", "porta", "token"}) não sobe aqui: ele roda no serviço do projeto (servico_projeto.py,
    um para N jobs) e a CLI recebe o cliente apontado para lá. O mesmo Ponte, sem servidores e numa porta fixa, é o
    anfitrião do serviço: o worker registra o token de cada job com os servidores dele (registrar)."""

    def __init__(self, servidores: dict[str, dict], host: str, cwd: str, log: Callable[[str], None], porta: int = 0) -> None:
        self.servidores, self.host, self.cwd, self.log = servidores, host, cwd, log
        self.token = secrets.token_hex(16)
        locais = {n: sv for n, sv in servidores.items() if not sv.get("servico")}
        self._tokens: dict[str, tuple[dict[str, dict], str]] = {self.token: (locais, cwd)} if locais else {}
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("0.0.0.0", porta))
        self._srv.listen(32)
        self.porta = self._srv.getsockname()[1]
        self._procs: list[subprocess.Popen] = []
        self._fechada = False
        threading.Thread(target=self._aceitar, daemon=True).start()

    def config(self) -> dict[str, dict]:
        """Os servidores como a CLI os recebe: o mesmo nome, com o cliente da ponte no lugar do comando."""
        out = {}
        for nome, s in self.servidores.items():
            sv = s.get("servico") if isinstance(s.get("servico"), dict) else None
            host, porta, token = (sv["host"], sv["porta"], sv["token"]) if sv else (self.host, self.porta, self.token)
            out[nome] = {"command": "node", "args": ["-e", PONTE_JS, str(host), str(porta), f"{token} {nome}"], "env": {},
                         **({"timeout_s": s["timeout_s"]} if s.get("timeout_s") else {})}
        return out

    def registrar(self, token: str, servidores: dict[str, dict], cwd: str) -> None:
        if len(token) < 32:
            raise ValueError("token curto demais")
        self._tokens[token] = ({n: sv for n, sv in servidores.items() if not sv.get("servico")}, cwd)

    def remover(self, token: str) -> None:
        self._tokens.pop(token, None)

    def fechar(self) -> None:
        self._fechada = True
        try:
            self._srv.close()
        except OSError:
            pass
        for p in list(self._procs):
            _matar(p)

    def _aceitar(self) -> None:
        while not self._fechada:
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._atender, args=(conn,), daemon=True).start()

    def _cabecalho(self, conn: socket.socket) -> tuple[str | None, bytes, tuple[dict[str, dict], str] | None]:
        conn.settimeout(10)
        buf = b""
        try:
            while b"\n" not in buf and len(buf) < CABECALHO_MAX:
                parte = conn.recv(CABECALHO_MAX)
                if not parte:
                    return None, b"", None
                buf += parte
        except OSError:
            return None, b"", None
        conn.settimeout(None)
        linha, _, resto = buf.partition(b"\n")
        token, _, nome = linha.decode("utf-8", "replace").strip().partition(" ")
        achado = next((v for t, v in list(self._tokens.items()) if hmac.compare_digest(token.encode(), t.encode())), None)
        if achado is None or nome not in achado[0]:
            return None, b"", None
        return nome, resto, achado

    def _atender(self, conn: socket.socket) -> None:
        nome, resto, achado = self._cabecalho(conn)
        if nome is None or achado is None:
            conn.close()
            return
        servidores, cwd = achado
        s = servidores[nome]
        env = {**{k: os.environ[k] for k in AMBIENTE_BASE if os.environ.get(k)}, **{k: str(v) for k, v in (s.get("env") or {}).items()}}
        inicio = time.monotonic()
        try:
            proc = subprocess.Popen([s["command"], *[str(a) for a in s.get("args") or []]], cwd=cwd, env=env,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        except OSError as e:
            self.log(f"[ponte] o MCP {nome} não subiu: {e}")
            conn.close()
            return
        self._procs.append(proc)
        m = {"mcp": nome, "compartilhavel": bool(s.get("compartilhavel")), **({"do_projeto": True} if s.get("do_projeto") else {}),
             "partida_s": None, "chamadas": 0, "bytes_entrada": 0, "bytes_saida": 0, "memoria_kb": None}

        # O tools/list grande vai enxuto ao agente (enxuto_mcp.py): a ponte passa as linhas por ele nos dois sentidos.
        if s.get("sob_demanda"):  # ocioso no repositório: só as três ferramentas da ponte (enxuto_mcp.SobDemanda)
            enx: enxuto_mcp.Enxuto | None = enxuto_mcp.SobDemanda()
        else:
            enx = enxuto_mcp.Enxuto() if nome not in enxuto_mcp.SEM_ENXUTO and s.get("enxuto", True) else None
        envio = threading.Lock()

        def ao_agente(dados: bytes) -> None:
            with envio:
                conn.sendall(dados)

        def ao_servidor(dados: bytes) -> None:
            m["chamadas"] += dados.count(b'"tools/call"')
            proc.stdin.write(dados)  # type: ignore[union-attr]
            proc.stdin.flush()  # type: ignore[union-attr]

        def entrada() -> None:  # do agente para o servidor
            linhas = enxuto_mcp.Linhas()
            try:
                assert proc.stdin is not None
                pedaco = resto
                while True:
                    if pedaco:
                        m["bytes_entrada"] += len(pedaco)
                        if enx is None:
                            ao_servidor(pedaco)
                        else:
                            for linha in linhas.pedaco(pedaco):
                                adiante, local = enx.de_agente(linha)
                                if adiante:
                                    ao_servidor(adiante)
                                if local:
                                    m["chamadas"] += 0 if isinstance(enx, enxuto_mcp.SobDemanda) else 1  # listar não é usar
                                    ao_agente(local)
                    pedaco = conn.recv(65536)
                    if not pedaco:
                        break
                if enx is not None and (sobra := linhas.fim()):
                    ao_servidor(sobra)
            except OSError:
                pass
            finally:
                try:
                    proc.stdin.close()  # type: ignore[union-attr]
                except OSError:
                    pass
                # O agente fechou: o servidor tem um instante para sair sozinho com o fim da entrada.
                threading.Timer(5, _matar, args=(proc,)).start()

        t = threading.Thread(target=entrada, daemon=True)
        t.start()
        # O fim do stderr, para dizer por que um servidor saiu sem responder (o -P sem PYTHONPATH, no 469 do DW3).
        erro = bytearray()

        def stderr() -> None:
            try:
                while dados := proc.stderr.read1(4096):  # type: ignore[union-attr]
                    erro.extend(dados)
                    del erro[:-ERRO_MAX]
            except (OSError, ValueError):
                pass

        t_erro = threading.Thread(target=stderr, daemon=True)
        t_erro.start()
        try:
            assert proc.stdout is not None
            saida = enxuto_mcp.Linhas()
            while dados := proc.stdout.read1(65536):  # type: ignore[attr-defined]
                if m["partida_s"] is None:
                    m["partida_s"] = round(time.monotonic() - inicio, 2)
                m["memoria_kb"] = _memoria_kb(proc.pid) or m["memoria_kb"]
                if enx is not None:
                    dados = b"".join(enx.de_servidor(l) for l in saida.pedaco(dados))
                # O que chega ao agente: com o enxuto, o catálogo curto (é ele que entra no contexto).
                m["bytes_saida"] += len(dados)
                if dados:
                    ao_agente(dados)
            if enx is not None and (sobra := saida.fim()):
                m["bytes_saida"] += len(sobra)
                ao_agente(sobra)
        except OSError:
            pass
        finally:
            m["memoria_kb"] = _memoria_kb(proc.pid) or m["memoria_kb"]
            _matar(proc)
            try:
                conn.close()
            except OSError:
                pass
            m["duracao_s"] = round(time.monotonic() - inicio, 1)
            if enx is not None and (e := enx.medida()):
                m["enxuto"] = e
            if m["partida_s"] is None:
                t_erro.join(1)
                motivo = erro.decode(errors="replace").strip().splitlines()[-1:] or [f"saiu com {proc.returncode}"]
                m["erro"] = motivo[0][-300:]
                self.log(f"[ponte] o MCP {nome} saiu sem responder: {m['erro']}")
            with _lock:
                _medidas.append(m)
            if proc in self._procs:
                self._procs.remove(proc)


def _matar(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, 9)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        pass

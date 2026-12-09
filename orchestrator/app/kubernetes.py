"""O cliente mínimo da API do Kubernetes que o deploy por Kubernetes usa (deploy_kubernetes.py): ler um Deployment, trocar a
imagem de um contêiner dele e dizer em que pé está o rollout. Sem kubectl nem biblioteca: HTTPS com o token de uma conta
de serviço e a CA do cluster, guardados numa conexão (connections.kind = 'kubernetes', o token e a CA cifrados com
VVBUILDER_SECRET_KEY).

    POST   /api/connections/kubernetes   cadastra um cluster ({name, server, token, ca?, client?}); confere com GET /version
    GET    /api/connections              (api_cliente) lista as conexões; a do cluster mostra só o endereço

A conta de serviço precisa de get e patch em deployments do namespace (o papel do exemplo em vvpost/docs/esteira-yaml.md).
"""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import clients, db, github

router = APIRouter()

TIMEOUT_S = 20
NOME_K8S = r"^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$"


class KubernetesError(Exception):
    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status


def cluster(nome: str) -> dict:
    """A conexão do cluster pelo nome: {server, token, ca}."""
    row = db.one("SELECT id, config, secret FROM connections WHERE kind = 'kubernetes' AND name = %s", nome)
    if row is None:
        raise KubernetesError(f"O cluster {nome} não está cadastrado (POST /api/connections/kubernetes).")
    segredo = github.unseal(row["secret"])
    return {"server": row["config"]["server"], "token": segredo.get("token") or "", "ca": segredo.get("ca") or None}


def _contexto(ca: str | None) -> ssl.SSLContext:
    return ssl.create_default_context(cadata=ca) if ca else ssl.create_default_context()


def call(c: dict, metodo: str, caminho: str, corpo: Any = None, tipo: str = "application/json") -> Any:
    url = c["server"].rstrip("/") + caminho
    dados = json.dumps(corpo).encode() if corpo is not None else None
    req = urllib.request.Request(url, data=dados, method=metodo,
                                 headers={"Authorization": f"Bearer {c['token']}", "Accept": "application/json",
                                          **({"Content-Type": tipo} if dados is not None else {})})
    try:
        abrir = {"context": _contexto(c.get("ca"))} if url.startswith("https://") else {}
        with urllib.request.urlopen(req, timeout=TIMEOUT_S, **abrir) as r:
            bruto = r.read().decode()
            return json.loads(bruto) if bruto else None
    except urllib.error.HTTPError as e:
        detalhe = e.read().decode(errors="replace")[:300]
        try:
            detalhe = json.loads(detalhe).get("message") or detalhe
        except ValueError:
            pass
        raise KubernetesError(f"O Kubernetes respondeu {e.code} em {metodo} {caminho}: {detalhe}", e.code) from None
    except (urllib.error.URLError, OSError) as e:
        raise KubernetesError(f"O Kubernetes não respondeu ({c['server']}): {getattr(e, 'reason', e)}") from None


def _deployment(namespace: str, nome: str) -> str:
    return f"/apis/apps/v1/namespaces/{urllib.parse.quote(namespace)}/deployments/{urllib.parse.quote(nome)}"


def ler(c: dict, namespace: str, nome: str) -> dict:
    return call(c, "GET", _deployment(namespace, nome))


def contentor(dep: dict, nome: str | None) -> dict:
    """O contêiner do Deployment: o do nome dado ou, sem nome, o único."""
    cs = dep["spec"]["template"]["spec"]["containers"]
    if nome:
        for x in cs:
            if x["name"] == nome:
                return x
        raise KubernetesError(f"O Deployment {dep['metadata']['name']} não tem o contêiner {nome} ({', '.join(x['name'] for x in cs)}).")
    if len(cs) != 1:
        raise KubernetesError(f"O Deployment {dep['metadata']['name']} tem {len(cs)} contêineres: diga qual (container).")
    return cs[0]


def trocar_imagem(c: dict, namespace: str, nome: str, container: str | None, imagem: str) -> tuple[str, str]:
    """Põe a imagem no contêiner (patch estratégico, como o kubectl set image). Devolve (contêiner, imagem anterior)."""
    x = contentor(ler(c, namespace, nome), container)
    call(c, "PATCH", _deployment(namespace, nome),
         {"spec": {"template": {"spec": {"containers": [{"name": x["name"], "image": imagem}]}}}},
         "application/strategic-merge-patch+json")
    return x["name"], x.get("image") or ""


def rollout(dep: dict) -> tuple[str, str]:
    """Em que pé está o rollout, como o kubectl rollout status: ("pronto" | "andando" | "falhou", texto)."""
    meta, spec, st = dep.get("metadata") or {}, dep.get("spec") or {}, dep.get("status") or {}
    for cond in st.get("conditions") or []:
        if cond.get("type") == "Progressing" and cond.get("reason") == "ProgressDeadlineExceeded":
            return "falhou", f"o rollout passou do prazo ({cond.get('message') or 'ProgressDeadlineExceeded'})"
    if int(st.get("observedGeneration") or 0) < int(meta.get("generation") or 0):
        return "andando", "o Kubernetes ainda não viu a mudança"
    quer = int(spec.get("replicas", 1))
    novos, total, prontos = int(st.get("updatedReplicas") or 0), int(st.get("replicas") or 0), int(st.get("availableReplicas") or 0)
    if novos < quer:
        return "andando", f"{novos} de {quer} réplicas com a versão nova"
    if total > novos:
        return "andando", f"{total - novos} réplica(s) antiga(s) saindo"
    if prontos < novos:
        return "andando", f"{prontos} de {novos} réplicas prontas"
    return "pronto", f"{novos} réplica(s) com a versão nova, prontas"


def imagem_atual(c: dict, namespace: str, nome: str, container: str | None) -> str:
    return contentor(ler(c, namespace, nome), container).get("image") or ""


# ------------------------------------------------------------------ cadastro do cluster

class ClusterInput(BaseModel):
    name: str = Field(min_length=2, max_length=60, pattern=r"^[a-z0-9][a-z0-9-]*$")
    server: str = Field(min_length=8, max_length=300, pattern=r"^https?://\S+$")
    token: str = Field(min_length=10, max_length=8000)
    ca: str | None = Field(default=None, max_length=20000)
    client: str | None = Field(default=None, max_length=41)


@router.post("/api/connections/kubernetes", status_code=201)
def conectar_cluster(body: ClusterInput):
    """Cadastra (ou troca) um cluster do Kubernetes: confere o endereço, o token e a CA com GET /version e guarda o token e a CA
    cifrados."""
    c = {"server": body.server.rstrip("/"), "token": body.token.strip(), "ca": (body.ca or "").strip() or None}
    if c["ca"] and "BEGIN CERTIFICATE" not in c["ca"]:
        raise HTTPException(400, "ca: o certificado da CA do cluster em PEM (-----BEGIN CERTIFICATE-----).")
    try:
        versao = call(c, "GET", "/version") or {}
    except KubernetesError as e:
        raise HTTPException(400, str(e)) from None
    except ssl.SSLError as e:
        raise HTTPException(400, f"TLS do cluster: {e}") from None
    if db.one("SELECT 1 FROM connections WHERE kind = 'kubernetes' AND name = %s", body.name):
        db.q("UPDATE connections SET config = %s, secret = %s, status = 'active', client_id = %s WHERE kind = 'kubernetes' AND name = %s",
             db.j({"server": c["server"]}), github.seal({"token": c["token"], "ca": c["ca"]}), clients.resolve(body.client), body.name)
    else:
        db.q("INSERT INTO connections (kind, name, config, secret, status, client_id) VALUES ('kubernetes', %s, %s, %s, 'active', %s)",
             body.name, db.j({"server": c["server"]}), github.seal({"token": c["token"], "ca": c["ca"]}), clients.resolve(body.client))
    db.log("connections", f"cluster {body.name} ({c['server']}, Kubernetes {versao.get('gitVersion') or '?'}) cadastrado")
    return {"name": body.name, "server": c["server"], "versao": versao.get("gitVersion")}

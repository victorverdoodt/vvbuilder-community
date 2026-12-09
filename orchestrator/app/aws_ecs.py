"""O cliente mínimo do Amazon ECS que o deploy por imagem usa (deploy_kubernetes.py): ler o serviço, pôr a imagem nova numa
revisão da task definition, apontar o serviço para ela e dizer em que pé está o rollout. Sem boto3: a API JSON do ECS
com assinatura SigV4, feita aqui, e a chave de acesso de um usuário (ou papel) IAM guardada numa conexão
(connections.kind = 'aws', a chave cifrada com VVBUILDER_SECRET_KEY).

    POST /api/connections/aws   cadastra uma conta ({name, region, access_key_id, secret_access_key, session_token?,
                                endpoint?, client?}); confere com ListClusters

A chave precisa de ecs:DescribeServices, ecs:DescribeTaskDefinition, ecs:RegisterTaskDefinition, ecs:UpdateService e
iam:PassRole nos papéis da task definition (a política do exemplo em vvpost/docs/esteira-yaml.md).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import clients, db, github

router = APIRouter()

TIMEOUT_S = 20
ALVO = "AmazonEC2ContainerServiceV20141113"
# O que a RegisterTaskDefinition aceita de volta do que a DescribeTaskDefinition devolve (o resto é da revisão: arn,
# revisão, status, compatibilidades calculadas, quem registrou e quando).
REGISTRAVEIS = ("family", "taskRoleArn", "executionRoleArn", "networkMode", "containerDefinitions", "volumes", "placementConstraints",
                "requiresCompatibilities", "cpu", "memory", "pidMode", "ipcMode", "proxyConfiguration", "inferenceAccelerators",
                "ephemeralStorage", "runtimePlatform", "enableFaultInjection")


class AwsError(Exception):
    def __init__(self, msg: str, status: int | None = None, codigo: str = ""):
        super().__init__(msg)
        self.status = status
        self.codigo = codigo


def conta(nome: str) -> dict:
    """A conexão da conta pelo nome: {region, endpoint, access_key_id, secret_access_key, session_token}."""
    row = db.one("SELECT config, secret FROM connections WHERE kind = 'aws' AND name = %s", nome)
    if row is None:
        raise AwsError(f"A conta AWS {nome} não está cadastrada (POST /api/connections/aws).")
    return {**row["config"], **github.unseal(row["secret"])}


# ------------------------------------------------------------------ SigV4

def _hmac(chave: bytes, texto: str) -> bytes:
    return hmac.new(chave, texto.encode(), hashlib.sha256).digest()


def assinar(c: dict, url: str, cabecalhos: dict[str, str], corpo: bytes, servico: str = "ecs",
            agora: datetime | None = None) -> dict[str, str]:
    """Os cabeçalhos do pedido com a assinatura SigV4 (Authorization, X-Amz-Date e, com credencial temporária,
    X-Amz-Security-Token). Só POST com corpo e sem query, que é o que a API JSON do ECS usa."""
    agora = agora or datetime.now(timezone.utc)
    data_hora, dia = agora.strftime("%Y%m%dT%H%M%SZ"), agora.strftime("%Y%m%d")
    u = urllib.parse.urlsplit(url)
    h = {k.lower(): " ".join(str(v).split()) for k, v in cabecalhos.items()}
    h["host"] = u.netloc
    h["x-amz-date"] = data_hora
    if c.get("session_token"):
        h["x-amz-security-token"] = c["session_token"]
    nomes = sorted(h)
    canonico = "\n".join(["POST", u.path or "/", "", "".join(f"{k}:{h[k]}\n" for k in nomes), ";".join(nomes),
                          hashlib.sha256(corpo).hexdigest()])
    escopo = f"{dia}/{c['region']}/{servico}/aws4_request"
    texto = "\n".join(["AWS4-HMAC-SHA256", data_hora, escopo, hashlib.sha256(canonico.encode()).hexdigest()])
    chave = _hmac(_hmac(_hmac(_hmac(f"AWS4{c['secret_access_key']}".encode(), dia), c["region"]), servico), "aws4_request")
    assinatura = hmac.new(chave, texto.encode(), hashlib.sha256).hexdigest()
    h["authorization"] = (f"AWS4-HMAC-SHA256 Credential={c['access_key_id']}/{escopo}, SignedHeaders={';'.join(nomes)}, "
                          f"Signature={assinatura}")
    return h


def endpoint(c: dict) -> str:
    return (c.get("endpoint") or f"https://ecs.{c['region']}.amazonaws.com").rstrip("/") + "/"


def call(c: dict, operacao: str, corpo: dict) -> dict:
    url = endpoint(c)
    dados = json.dumps(corpo).encode()
    h = assinar(c, url, {"Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": f"{ALVO}.{operacao}"}, dados)
    req = urllib.request.Request(url, data=dados, method="POST", headers=h)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            bruto = r.read().decode()
            return json.loads(bruto) if bruto else {}
    except urllib.error.HTTPError as e:
        bruto = e.read().decode(errors="replace")[:500]
        codigo, msg = "", bruto
        try:
            j = json.loads(bruto)
            codigo, msg = str(j.get("__type") or "").split("#")[-1], j.get("message") or j.get("Message") or bruto
        except ValueError:
            pass
        raise AwsError(f"O ECS respondeu {e.code} em {operacao}: {codigo + ': ' if codigo else ''}{msg}", e.code, codigo) from None
    except (urllib.error.URLError, OSError) as e:
        raise AwsError(f"O ECS não respondeu ({url}): {getattr(e, 'reason', e)}") from None


# ------------------------------------------------------------------ serviço e task definition

def servico(c: dict, cluster: str, nome: str) -> dict:
    res = call(c, "DescribeServices", {"cluster": cluster, "services": [nome]})
    for s in res.get("services") or []:
        if s.get("status") != "INACTIVE":
            return s
    falha = next(iter(res.get("failures") or []), {})
    raise AwsError(f"O serviço {nome} não existe no cluster {cluster} do ECS ({falha.get('reason') or 'MISSING'}).")


def task_definition(c: dict, arn: str) -> dict:
    return call(c, "DescribeTaskDefinition", {"taskDefinition": arn})["taskDefinition"]


def contentor(td: dict, nome: str | None) -> dict:
    """O contêiner da task definition: o do nome dado ou, sem nome, o único."""
    cs = td.get("containerDefinitions") or []
    if nome:
        for x in cs:
            if x.get("name") == nome:
                return x
        raise AwsError(f"A task definition {td.get('family')} não tem o contêiner {nome} ({', '.join(x.get('name', '?') for x in cs)}).")
    if len(cs) != 1:
        raise AwsError(f"A task definition {td.get('family')} tem {len(cs)} contêineres: diga qual (container).")
    return cs[0]


def trocar_imagem(c: dict, cluster: str, nome: str, container: str | None, imagem: str) -> tuple[str, str, str]:
    """Registra uma revisão da task definition do serviço com a imagem nova no contêiner e aponta o serviço para ela (o
    ECS faz o rollout). Devolve (contêiner, imagem anterior, arn da revisão nova)."""
    s = servico(c, cluster, nome)
    td = task_definition(c, s["taskDefinition"])
    x = contentor(td, container)
    antes = x.get("image") or ""
    nova = {k: copy for k in REGISTRAVEIS if (copy := td.get(k)) not in (None, [], {})}
    nova["containerDefinitions"] = [{**d, "image": imagem} if d.get("name") == x["name"] else d for d in td["containerDefinitions"]]
    arn = call(c, "RegisterTaskDefinition", nova)["taskDefinition"]["taskDefinitionArn"]
    call(c, "UpdateService", {"cluster": cluster, "service": nome, "taskDefinition": arn})
    return x["name"], antes, arn


def rollout(s: dict) -> tuple[str, str]:
    """Em que pé está o rollout do serviço, pelo deployment PRIMARY: ("pronto" | "andando" | "falhou", texto)."""
    deps = s.get("deployments") or []
    p = next((d for d in deps if d.get("status") == "PRIMARY"), None)
    if p is None:
        return "andando", "o ECS ainda não abriu o deployment"
    estado, quer, rodando = p.get("rolloutState"), int(p.get("desiredCount") or 0), int(p.get("runningCount") or 0)
    if estado == "FAILED":
        return "falhou", p.get("rolloutStateReason") or "o ECS marcou o deployment como FAILED"
    velhos = [d for d in deps if d.get("status") == "ACTIVE" and int(d.get("runningCount") or 0) > 0]
    if estado == "COMPLETED" or (estado is None and rodando >= quer and not velhos):
        return "pronto", f"{rodando} tarefa(s) com a versão nova, prontas"
    if velhos:
        return "andando", f"{rodando} de {quer} tarefas novas; {sum(int(d.get('runningCount') or 0) for d in velhos)} antiga(s) saindo"
    return "andando", f"{rodando} de {quer} tarefas novas rodando"


def estado(c: dict, cluster: str, nome: str, container: str | None) -> tuple[str, str, str]:
    """(imagem no deployment PRIMARY, estado do rollout, texto)."""
    s = servico(c, cluster, nome)
    p = next((d for d in s.get("deployments") or [] if d.get("status") == "PRIMARY"), None)
    td = task_definition(c, (p or {}).get("taskDefinition") or s["taskDefinition"])
    return contentor(td, container).get("image") or "", *rollout(s)


# ------------------------------------------------------------------ cadastro da conta

class ContaInput(BaseModel):
    name: str = Field(min_length=2, max_length=60, pattern=r"^[a-z0-9][a-z0-9-]*$", examples=["acme"])
    region: str = Field(min_length=6, max_length=30, pattern=r"^[a-z]{2}(-[a-z]+)+-\d$", examples=["sa-east-1"])
    access_key_id: str = Field(min_length=16, max_length=128, pattern=r"^[A-Z0-9]+$", examples=["AKIAEXEMPLOEXEMPLO1"])
    secret_access_key: str = Field(min_length=16, max_length=200)
    session_token: str | None = Field(default=None, max_length=4000)
    # Outro endereço do ECS (VPC endpoint, simulador); vazio: https://ecs.<região>.amazonaws.com.
    endpoint: str | None = Field(default=None, max_length=300, pattern=r"^https?://\S+$")
    client: str | None = Field(default=None, max_length=41)


@router.post("/api/connections/aws", status_code=201)
def conectar_conta(body: ContaInput):
    """Cadastra (ou troca) uma conta AWS para o deploy no ECS: confere a chave com ListClusters e guarda a chave cifrada."""
    config = {"region": body.region, **({"endpoint": body.endpoint.rstrip("/")} if body.endpoint else {})}
    segredo = {"access_key_id": body.access_key_id, "secret_access_key": body.secret_access_key.strip(),
               **({"session_token": body.session_token.strip()} if body.session_token else {})}
    try:
        n = len(call({**config, **segredo}, "ListClusters", {"maxResults": 100}).get("clusterArns") or [])
    except AwsError as e:
        raise HTTPException(400, str(e)) from None
    cliente = clients.resolve(body.client)
    if db.one("SELECT 1 FROM connections WHERE kind = 'aws' AND name = %s", body.name):
        db.q("UPDATE connections SET config = %s, secret = %s, status = 'active', client_id = %s WHERE kind = 'aws' AND name = %s",
             db.j(config), github.seal(segredo), cliente, body.name)
    else:
        db.q("INSERT INTO connections (kind, name, config, secret, status, client_id) VALUES ('aws', %s, %s, %s, 'active', %s)",
             body.name, db.j(config), github.seal(segredo), cliente)
    db.log("connections", f"conta AWS {body.name} ({body.region}, {n} cluster(s) do ECS) cadastrada")
    return {"name": body.name, "region": body.region, "clusters": n}

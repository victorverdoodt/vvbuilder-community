"""Deploy no Amazon ECS (aws_ecs.py, deploy_kubernetes.py): a assinatura SigV4, a etapa no arquivo da esteira, o estado do
rollout, a troca da imagem por uma revisão da task definition, a aprovação da produção no painel, o circuit breaker e o
cadastro da conta. O ECS é um servidor HTTP falso em memória que fala a API JSON (o endpoint da conta aponta para ele). A
parte do banco precisa de VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_deploy_aws_ecs
"""

import copy
import json
import os
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import yaml
from fastapi import HTTPException

from app import esteira  # noqa: F401  (carrega esteira antes de esteira_validacao)
from app import aws_ecs, db, deploy_actions, deploy_kubernetes as dk, github
from app import esteira_arquivo as ea
from app import esteira_validacao as ev

DB = os.environ.get("VVBUILDER_TEST_DB")
REPO = {"repo": "acme/api", "branch": "develop",
        "etapas": ["desenvolver", {"staging": {"aws_ecs": "acme", "cluster": "acme-hml", "servico": "api",
                                               "imagem": "123.dkr.ecr.sa-east-1.amazonaws.com/api:{sha_curto}"}},
                   "aprovar", {"producao": {"aws_ecs": "acme", "cluster": "acme-prod"}}]}
PAINEL = {"max_fixes": 3, "require_approval": True, "auto_approve_score": 101, "default_agent": "claude"}
CONTA = {"region": "sa-east-1", "access_key_id": "AKIDEXAMPLEEXAMPLE", "secret_access_key": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"}


class Assinatura(unittest.TestCase):
    URL = "https://ecs.sa-east-1.amazonaws.com/"
    CORPO = json.dumps({"cluster": "acme", "services": ["api"]}).encode()
    CAB = {"Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": f"{aws_ecs.ALVO}.DescribeServices"}

    def test_vetores_fixos(self):
        # Conferidos com o SigV4Auth do botocore 1.44 no mesmo instante.
        agora = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
        h = aws_ecs.assinar(CONTA, self.URL, self.CAB, self.CORPO, agora=agora)
        self.assertEqual(h["x-amz-date"], "20261209T120000Z")
        self.assertTrue(h["authorization"].endswith("Signature=9db83b5653c3c575e62a3a79ff474f63b85a1d0a467b5182dacb07cc6761a991"))
        self.assertIn("SignedHeaders=content-type;host;x-amz-date;x-amz-target,", h["authorization"])
        h = aws_ecs.assinar({**CONTA, "session_token": "TOKEN/temporario"}, self.URL, self.CAB, self.CORPO, agora=agora)
        self.assertEqual(h["x-amz-security-token"], "TOKEN/temporario")
        self.assertTrue(h["authorization"].endswith("Signature=28495cfeee2ca3ccc9390da98ce34eb18b588996881cbd4645ccdd525d9b4b82"))

    def test_igual_ao_botocore(self):
        try:
            from botocore.auth import SigV4Auth
            from botocore.awsrequest import AWSRequest
            from botocore.credentials import Credentials
        except ImportError:
            self.skipTest("sem botocore")
        for tok in (None, "TOKEN/temporario"):
            req = AWSRequest(method="POST", url=self.URL, data=self.CORPO, headers=dict(self.CAB))
            SigV4Auth(Credentials(CONTA["access_key_id"], CONTA["secret_access_key"], tok), "ecs", "sa-east-1").add_auth(req)
            agora = datetime.strptime(req.headers["X-Amz-Date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            c = {**CONTA, **({"session_token": tok} if tok else {})}
            self.assertEqual(aws_ecs.assinar(c, self.URL, self.CAB, self.CORPO, agora=agora)["authorization"], req.headers["Authorization"])


class Arquivo(unittest.TestCase):
    def test_vira_deploy_por_imagem_e_volta_igual(self):
        c = ea.campos(ev.validar_repo(REPO, 0))
        self.assertEqual(c["deploy_kubernetes"], {"branch": "develop", "imagem": "123.dkr.ecr.sa-east-1.amazonaws.com/api:{sha_curto}",
                                                  "staging": {"aws": "acme", "cluster": "acme-hml", "servico": "api"},
                                                  "producao": {"aws": "acme", "cluster": "acme-prod", "servico": "api"}})
        with mock.patch.object(db, "settings", return_value=PAINEL):
            doc = ev.validar({"versao": 1, "repositorios": [REPO]})
            texto = ea.para_yaml(doc)
            self.assertEqual(ev.validar(yaml.safe_load(texto))["repositorios"][0]["etapas"], doc["repositorios"][0]["etapas"])
        row = {"id": 1, "name": "acme/api", "full_name": "acme/api", "default_branch": "develop", "esteira": {}, "vvcloud_app": None,
               "vvcloud_service": None, "deploy_branches": None, "mobile_release": None, "vvpost_project": "api",
               "vvpost_workspace": "vvpost", "vvpost_environment": "vvbuilder", "deploy_kubernetes": c["deploy_kubernetes"]}
        with mock.patch.object(esteira, "_fonte", return_value=None), mock.patch.object(esteira, "regras", return_value={}), \
                mock.patch.object(db, "settings", return_value=PAINEL):
            spec, _ = ea.de_banco(row)
        self.assertEqual(spec["etapas"][1:], doc["repositorios"][0]["etapas"][1:])

    def test_explica_as_etapas(self):
        with mock.patch.object(db, "settings", return_value=PAINEL):
            doc = ev.validar({"versao": 1, "repositorios": [REPO]})
            texto = ea.para_yaml(doc)
        self.assertIn("task definition do serviço api", texto)
        self.assertIn("cluster acme-prod do ECS", texto)

    def test_recusa_o_que_nao_fecha(self):
        st, pr = REPO["etapas"][1]["staging"], REPO["etapas"][3]
        ruins = [
            ["desenvolver", {"staging": {**st, "imagem": "ecr/api:latest"}}, "aprovar", pr],                # sem {sha}
            ["desenvolver", {"staging": {**st, "servico": "api web"}}, "aprovar", pr],
            ["desenvolver", {"staging": {**st, "aws_ecs": "Acme"}}, "aprovar", pr],
            ["desenvolver", {"staging": {**st, "namespace": "x"}}, "aprovar", pr],                          # chave de outro provedor
            ["desenvolver", {"staging": st}, "aprovar", {"producao": {"aws_ecs": "acme", "cluster": "acme-hml"}}],  # o mesmo
            ["desenvolver", {"staging": st}, "aprovar", {"producao": {"kubernetes": "k", "namespace": "acme"}}],
            ["desenvolver", {"staging": st}, "aprovar", "producao"],
            ["desenvolver", {"staging": st}, {"promover": "main"}, "aprovar", pr],
        ]
        for etapas in ruins:
            with self.assertRaises(esteira.Invalido, msg=str(etapas)):
                ev.validar_repo({**REPO, "etapas": etapas}, 0)


def svc(*deps, td="arn:td/api:1"):
    return {"serviceName": "api", "status": "ACTIVE", "taskDefinition": td, "deployments": list(deps)}


class Rollout(unittest.TestCase):
    def test_estados(self):
        p = {"status": "PRIMARY", "desiredCount": 2, "runningCount": 2}
        self.assertEqual(aws_ecs.rollout(svc({**p, "rolloutState": "COMPLETED"}))[0], "pronto")
        self.assertEqual(aws_ecs.rollout(svc({**p, "rolloutState": "IN_PROGRESS", "runningCount": 1}))[0], "andando")
        velho = {"status": "ACTIVE", "runningCount": 1}
        self.assertEqual(aws_ecs.rollout(svc({**p, "rolloutState": "IN_PROGRESS"}, velho))[0], "andando")
        self.assertEqual(aws_ecs.rollout(svc({**p, "rolloutState": "FAILED", "rolloutStateReason": "circuit breaker"})),
                         ("falhou", "circuit breaker"))
        self.assertEqual(aws_ecs.rollout(svc(p))[0], "pronto")  # sem rolloutState (deployment controller antigo)
        self.assertEqual(aws_ecs.rollout(svc())[0], "andando")

    def test_contentor(self):
        td = {"family": "api", "containerDefinitions": [{"name": "api"}, {"name": "proxy"}]}
        self.assertEqual(aws_ecs.contentor(td, "proxy")["name"], "proxy")
        for nome in (None, "outro"):
            with self.assertRaises(aws_ecs.AwsError):
                aws_ecs.contentor(td, nome)


class EcsFalso:
    """Serviços e task definitions em memória, atrás de um servidor HTTP que fala a API JSON do ECS."""

    def __init__(self):
        self.tds = {}
        self.servicos = {}
        self.chamadas = []
        self.erro = None
        for cluster in ("acme-hml", "acme-prod"):
            arn = self._registrar({"family": f"api-{cluster}", "networkMode": "awsvpc", "cpu": "256", "memory": "512",
                                   "executionRoleArn": "arn:aws:iam::123:role/exec", "requiresCompatibilities": ["FARGATE"],
                                   "containerDefinitions": [{"name": "api", "image": "ecr/api:velha", "essential": True}]})
            self.servicos[cluster] = {"serviceName": "api", "status": "ACTIVE", "taskDefinition": arn, "deployments": [
                {"status": "PRIMARY", "taskDefinition": arn, "desiredCount": 1, "runningCount": 1, "rolloutState": "COMPLETED"}]}
        falso = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                corpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                op = self.headers["X-Amz-Target"].split(".")[-1]
                falso.chamadas.append((op, corpo, self.headers.get("Authorization", "")))
                status, res = falso.responder(op, corpo)
                dados = json.dumps(res).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/x-amz-json-1.1")
                self.send_header("Content-Length", str(len(dados)))
                self.end_headers()
                self.wfile.write(dados)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def _registrar(self, td):
        n = sum(1 for a in self.tds if a.startswith(f"arn:td/{td['family']}:")) + 1
        arn = f"arn:td/{td['family']}:{n}"
        self.tds[arn] = {**copy.deepcopy(td), "taskDefinitionArn": arn, "revision": n, "status": "ACTIVE",
                         "registeredBy": "arn:aws:iam::123:user/ci", "compatibilities": ["EC2", "FARGATE"]}
        return arn

    def responder(self, op, c):
        if self.erro and op in ("RegisterTaskDefinition", "UpdateService"):
            return 400, {"__type": "com.amazon.coral.service#AccessDeniedException", "message": "not authorized"}
        if op == "ListClusters":
            return 200, {"clusterArns": [f"arn:cluster/{x}" for x in self.servicos]}
        if op == "DescribeServices":
            s = self.servicos.get(c["cluster"])
            if s is None or c["services"] != ["api"]:
                return 200, {"services": [], "failures": [{"reason": "MISSING"}]}
            return 200, {"services": [copy.deepcopy(s)], "failures": []}
        if op == "DescribeTaskDefinition":
            return 200, {"taskDefinition": copy.deepcopy(self.tds[c["taskDefinition"]])}
        if op == "RegisterTaskDefinition":
            proibidas = {"taskDefinitionArn", "revision", "status", "registeredBy", "compatibilities"} & set(c)
            if proibidas:
                return 400, {"__type": "ClientException", "message": f"campos que não se registram: {proibidas}"}
            return 200, {"taskDefinition": self.tds[self._registrar(c)]}
        if op == "UpdateService":
            s = self.servicos[c["cluster"]]
            for d in s["deployments"]:
                d["status"] = "ACTIVE"
            s["taskDefinition"] = c["taskDefinition"]
            s["deployments"].insert(0, {"status": "PRIMARY", "taskDefinition": c["taskDefinition"], "desiredCount": 1,
                                        "runningCount": 0, "rolloutState": "IN_PROGRESS"})
            return 200, {"service": copy.deepcopy(s)}
        return 400, {"__type": "UnknownOperationException"}

    def terminar(self, cluster, falhar=False, voltar=False):
        s = self.servicos[cluster]
        p = s["deployments"][0]
        if falhar:
            p.update(rolloutState="FAILED", rolloutStateReason="ECS deployment circuit breaker: tasks failed to start.")
        elif voltar:  # o circuit breaker com rollback: um deployment novo com a revisão anterior
            p.update(status="ACTIVE", rolloutState="FAILED")
            antes = s["deployments"][1]["taskDefinition"]
            s["taskDefinition"] = antes
            s["deployments"].insert(0, {"status": "PRIMARY", "taskDefinition": antes, "desiredCount": 1, "runningCount": 1,
                                        "rolloutState": "IN_PROGRESS"})
        else:
            p.update(runningCount=1, rolloutState="COMPLETED")
            s["deployments"] = [p]

    def imagem(self, cluster):
        return self.tds[self.servicos[cluster]["taskDefinition"]]["containerDefinitions"][0]["image"]

    def parar(self):
        self.srv.shutdown()
        self.srv.server_close()


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from cryptography.fernet import Fernet

        from app import replicas
        if db.DATABASE_URL != DB or db.pool.closed:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            db.DATABASE_URL = DB
            db.pool = ConnectionPool(DB, min_size=1, max_size=5, open=False,
                                     kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
        if db.pool.closed:
            db.pool.open(wait=True)
        with db.pool.connection() as c:
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
        db.init()
        db.script(replicas.SCHEMA)
        db.script(dk.SCHEMA)
        self.ecs = EcsFalso()
        self.addCleanup(self.ecs.parar)
        self.head = ["a" * 40]
        self.patches = [mock.patch.object(deploy_actions, "cabeca", lambda r, b: self.head[0]),
                        mock.patch.object(github, "_fernet", Fernet(Fernet.generate_key()))]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        r = aws_ecs.conectar_conta(aws_ecs.ContaInput(name="acme", region="sa-east-1", access_key_id=CONTA["access_key_id"],
                                                      secret_access_key=CONTA["secret_access_key"], endpoint=self.ecs.url))
        self.assertEqual(r["clusters"], 2)
        conn = db.one("INSERT INTO connections (kind, name) VALUES ('github', 'gh') RETURNING id")["id"]
        cfg = ea.campos(ev.validar_repo(REPO, 0))["deploy_kubernetes"]
        db.one("""INSERT INTO repos (name, kind, connection_id, full_name, default_branch, deploy_kubernetes)
                  VALUES ('acme/api', 'github', %s, 'acme/api', 'develop', %s) RETURNING id""", conn, db.j(cfg))

    def volta(self):
        dk._cabecas_em = 0.0
        dk.tick()

    def status(self, job_id):
        return db.one("SELECT status FROM jobs WHERE id = %s", job_id)["status"]

    def commit(self, sha):
        self.head[0] = sha
        self.volta()
        return db.q("SELECT id FROM jobs ORDER BY id")[-1]["id"]

    def textos(self, j):
        return [e["text"] for e in db.q("SELECT text FROM job_events WHERE job_id = %s ORDER BY id", j)]

    def test_conta_cifrada_e_assinada(self):
        row = db.one("SELECT config, secret FROM connections WHERE kind = 'aws' AND name = 'acme'")
        self.assertEqual(row["config"], {"region": "sa-east-1", "endpoint": self.ecs.url})
        self.assertNotIn(CONTA["secret_access_key"].encode(), bytes(row["secret"]))
        self.assertEqual(aws_ecs.conta("acme")["secret_access_key"], CONTA["secret_access_key"])
        self.assertTrue(self.ecs.chamadas[0][2].startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLEEXAMPLE/"))
        with mock.patch.object(aws_ecs, "call", side_effect=aws_ecs.AwsError("O ECS respondeu 400: UnrecognizedClientException")), \
                self.assertRaises(HTTPException):
            aws_ecs.conectar_conta(aws_ecs.ContaInput(name="outra", region="us-east-1", access_key_id="AKIAXXXXXXXXXXXXXXXX",
                                                      secret_access_key="x" * 40))
        with self.assertRaises(aws_ecs.AwsError):
            aws_ecs.conta("outra")

    def test_staging_aprovacao_e_producao(self):
        self.volta()
        j = self.commit("b" * 40)
        self.assertEqual(self.ecs.imagem("acme-hml"), "123.dkr.ecr.sa-east-1.amazonaws.com/api:bbbbbbb")
        self.assertEqual(self.ecs.imagem("acme-prod"), "ecr/api:velha")
        nova = self.ecs.tds[self.ecs.servicos["acme-hml"]["taskDefinition"]]
        self.assertEqual((nova["revision"], nova["cpu"], nova["executionRoleArn"]), (2, "256", "arn:aws:iam::123:role/exec"))
        self.volta()
        self.assertEqual(self.status(j), "running")
        with self.assertRaises(HTTPException):
            dk.decidir(j, True, "ana")
        self.ecs.terminar("acme-hml")
        self.volta()
        self.assertEqual(self.status(j), "awaiting_production")
        dk.aprovar_producao(j, dk.Producao(aprovar=True, by="ana"))
        self.assertEqual(self.ecs.imagem("acme-prod"), "123.dkr.ecr.sa-east-1.amazonaws.com/api:bbbbbbb")
        self.ecs.terminar("acme-prod")
        self.volta()
        self.assertEqual(self.status(j), "released")
        job = db.one("SELECT title, result FROM jobs WHERE id = %s", j)
        self.assertIn("no ECS", job["title"])
        self.assertEqual(job["result"]["aws_ecs"]["producao"]["task_definition"], "arn:td/api-acme-prod:2")
        self.assertTrue(any("serviço api em acme-hml (ECS, conta acme)" in t and "de ecr/api:velha" in t for t in self.textos(j)))

    def test_rollout_que_falha_e_o_retomar(self):
        self.volta()
        j = self.commit("b" * 40)
        self.ecs.terminar("acme-hml", falhar=True)
        self.volta()
        self.assertEqual(self.status(j), "release_failed")
        self.assertIn("circuit breaker", self.textos(j)[-1])
        job = db.one("SELECT status, result, agent, ticket FROM jobs WHERE id = %s", j)
        self.assertTrue(dk.refazer(j, job))
        self.assertEqual(self.status(j), "running")
        self.assertEqual(self.ecs.servicos["acme-hml"]["taskDefinition"], "arn:td/api-acme-hml:3")

    def test_circuit_breaker_que_volta_a_revisao_anterior(self):
        self.volta()
        j = self.commit("b" * 40)
        self.ecs.terminar("acme-hml", voltar=True)
        self.volta()
        self.assertEqual(self.status(j), "release_failed")
        self.assertIn("voltou a ecr/api:velha", self.textos(j)[-1])

    def test_sem_permissao_falha_dizendo_o_que_falta(self):
        self.volta()
        self.ecs.erro = True
        j = self.commit("b" * 40)
        self.assertEqual(self.status(j), "release_failed")
        self.assertIn("iam:PassRole", self.textos(j)[-1])


if __name__ == "__main__":
    unittest.main()

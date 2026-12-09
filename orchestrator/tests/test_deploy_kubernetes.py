"""Deploy no Kubernetes (deploy_kubernetes.py, kubernetes.py): a etapa no arquivo da esteira, o estado do rollout, a troca
da imagem no staging, a aprovação da produção no painel, a recusa, o pedido superado e o Retomar. O cluster é um falso em
memória; o teste contra um cluster de verdade é o scripts/kubernetes_e2e.py (o kind do CI). A parte do banco precisa de
VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_deploy_kubernetes
"""

import copy
import os
import unittest
from unittest import mock

import yaml
from fastapi import HTTPException

from app import esteira  # noqa: F401  (carrega esteira antes de esteira_validacao)
from app import db, deploy_actions, deploy_kubernetes as dk, github, kubernetes
from app import esteira_arquivo as ea
from app import esteira_validacao as ev

DB = os.environ.get("VVBUILDER_TEST_DB")
REPO = {"repo": "acme/api", "branch": "develop",
        "etapas": ["desenvolver", {"staging": {"kubernetes": "acme-hml", "namespace": "acme", "deployment": "api",
                                               "imagem": "ghcr.io/acme/api:{sha}"}},
                   "aprovar", {"producao": {"kubernetes": "acme-prod", "namespace": "acme"}}]}
PAINEL = {"max_fixes": 3, "require_approval": True, "auto_approve_score": 101, "default_agent": "claude"}


def dep(gen=2, obs=2, quer=2, novos=2, total=2, prontos=2, conds=()):
    return {"metadata": {"name": "api", "generation": gen}, "spec": {"replicas": quer},
            "status": {"observedGeneration": obs, "updatedReplicas": novos, "replicas": total, "availableReplicas": prontos,
                       "conditions": list(conds)}}


class Arquivo(unittest.TestCase):
    def test_vira_deploy_kubernetes_e_volta_igual(self):
        c = ea.campos(ev.validar_repo(REPO, 0))
        self.assertEqual(c["deploy_kubernetes"], {"branch": "develop", "imagem": "ghcr.io/acme/api:{sha}",
                                                  "staging": {"cluster": "acme-hml", "namespace": "acme", "deployment": "api"},
                                                  "producao": {"cluster": "acme-prod", "namespace": "acme", "deployment": "api"}})
        self.assertIsNone(c["vvcloud_app"])
        with mock.patch.object(db, "settings", return_value=PAINEL):
            doc = ev.validar({"versao": 1, "repositorios": [REPO]})
            self.assertEqual(ev.validar(yaml.safe_load(ea.para_yaml(doc)))["repositorios"][0]["etapas"], doc["repositorios"][0]["etapas"])
        row = {"id": 1, "name": "acme/api", "full_name": "acme/api", "default_branch": "develop", "esteira": {}, "vvcloud_app": None,
               "vvcloud_service": None, "deploy_branches": None, "mobile_release": None, "vvpost_project": "api",
               "vvpost_workspace": "vvpost", "vvpost_environment": "vvbuilder", "deploy_kubernetes": c["deploy_kubernetes"]}
        with mock.patch.object(esteira, "_fonte", return_value=None), mock.patch.object(esteira, "regras", return_value={}), \
                mock.patch.object(db, "settings", return_value=PAINEL):
            spec, _ = ea.de_banco(row)
        self.assertEqual(spec["etapas"][1:], doc["repositorios"][0]["etapas"][1:])

    def test_recusa_o_que_nao_fecha(self):
        st = REPO["etapas"][1]["staging"]
        ruins = [
            ["desenvolver", {"staging": {**st, "imagem": "ghcr.io/acme/api:latest"}}, "aprovar", REPO["etapas"][3]],   # sem {sha}
            ["desenvolver", {"staging": {**st, "imagem": "ghcr.io/acme/{x}:{sha}"}}, "aprovar", REPO["etapas"][3]],
            ["desenvolver", {"staging": {**st, "namespace": "Acme"}}, "aprovar", REPO["etapas"][3]],
            ["desenvolver", {"staging": st}, "aprovar", {"producao": {"kubernetes": "acme-hml", "namespace": "acme"}}],  # o mesmo
            ["desenvolver", {"staging": st}, "aprovar", "producao"],
            ["desenvolver", {"staging": st}, {"aprovar": "vvcloud"}, REPO["etapas"][3]],
            ["desenvolver", {"staging": st}, {"promover": "main"}, "aprovar", REPO["etapas"][3]],
        ]
        for etapas in ruins:
            with self.assertRaises(esteira.Invalido, msg=str(etapas)):
                ev.validar_repo({**REPO, "etapas": etapas}, 0)

    def test_imagem_do_commit(self):
        self.assertEqual(dk.imagem_do("ghcr.io/a/b:{sha_curto}", "abcdef123456"), "ghcr.io/a/b:abcdef1")
        self.assertEqual(dk.imagem_do("ghcr.io/a/b:{sha}", "abc"), "ghcr.io/a/b:abc")


class Rollout(unittest.TestCase):
    def test_estados(self):
        self.assertEqual(kubernetes.rollout(dep())[0], "pronto")
        self.assertEqual(kubernetes.rollout(dep(gen=3))[0], "andando")
        self.assertEqual(kubernetes.rollout(dep(novos=1))[0], "andando")
        self.assertEqual(kubernetes.rollout(dep(total=3))[0], "andando")      # réplica antiga saindo
        self.assertEqual(kubernetes.rollout(dep(prontos=1))[0], "andando")
        prazo = {"type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded", "message": "ImagePullBackOff"}
        self.assertEqual(kubernetes.rollout(dep(novos=1, conds=[prazo])), ("falhou", "o rollout passou do prazo (ImagePullBackOff)"))

    def test_contentor(self):
        d = {"metadata": {"name": "api"}, "spec": {"template": {"spec": {"containers": [{"name": "api"}, {"name": "proxy"}]}}}}
        self.assertEqual(kubernetes.contentor(d, "proxy")["name"], "proxy")
        for nome in (None, "outro"):
            with self.assertRaises(kubernetes.KubernetesError):
                kubernetes.contentor(d, nome)


class ClusterFalso:
    """Deployments em memória; responde ao que kubernetes.call recebe."""

    def __init__(self):
        self.deps = {}
        for cluster in ("acme-hml", "acme-prod"):
            self.deps[(cluster, "acme", "api")] = {
                "metadata": {"name": "api", "generation": 1},
                "spec": {"replicas": 1, "template": {"spec": {"containers": [{"name": "api", "image": "ghcr.io/acme/api:velha"}]}}},
                "status": {"observedGeneration": 1, "updatedReplicas": 1, "replicas": 1, "availableReplicas": 1}}
        self.patches = []
        self.erro = None

    def call(self, c, metodo, caminho, corpo=None, tipo="application/json"):
        partes = caminho.split("/")
        chave = (c["server"], partes[5], partes[7])
        d = self.deps[chave]
        if metodo == "GET":
            return copy.deepcopy(d)
        if self.erro:
            raise kubernetes.KubernetesError("proibido", self.erro)
        self.patches.append((chave, tipo, corpo))
        novo = corpo["spec"]["template"]["spec"]["containers"][0]
        for x in d["spec"]["template"]["spec"]["containers"]:
            if x["name"] == novo["name"]:
                x["image"] = novo["image"]
        d["metadata"]["generation"] += 1
        d["status"].update(updatedReplicas=0)  # o rollout começa
        return d

    def terminar(self, cluster, falhar=False):
        d = self.deps[(cluster, "acme", "api")]
        d["status"]["observedGeneration"] = d["metadata"]["generation"]
        if falhar:
            d["status"]["conditions"] = [{"type": "Progressing", "reason": "ProgressDeadlineExceeded", "message": "ImagePullBackOff"}]
        else:
            d["status"].update(updatedReplicas=1, replicas=1, availableReplicas=1, conditions=[])

    def imagem(self, cluster):
        return self.deps[(cluster, "acme", "api")]["spec"]["template"]["spec"]["containers"][0]["image"]


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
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
        conn = db.one("INSERT INTO connections (kind, name) VALUES ('github', 'gh') RETURNING id")["id"]
        cfg = ea.campos(ev.validar_repo(REPO, 0))["deploy_kubernetes"]
        self.repo = db.one("""INSERT INTO repos (name, kind, connection_id, full_name, default_branch, deploy_kubernetes)
                              VALUES ('acme/api', 'github', %s, 'acme/api', 'develop', %s) RETURNING id""", conn, db.j(cfg))["id"]
        self.k8s, self.head = ClusterFalso(), ["a" * 40]
        self.patches = [mock.patch.object(deploy_actions, "cabeca", lambda r, b: self.head[0]),
                        mock.patch.object(kubernetes, "call", self.k8s.call),
                        mock.patch.object(kubernetes, "cluster", lambda nome: {"server": nome, "token": "t", "ca": None})]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def volta(self):
        dk._cabecas_em = 0.0
        dk.tick()

    def jobs(self):
        return db.q("SELECT id, status, agent, ticket, driver FROM jobs ORDER BY id")

    def status(self, job_id):
        return db.one("SELECT status FROM jobs WHERE id = %s", job_id)["status"]

    def commit(self, sha):
        self.head[0] = sha
        self.volta()
        return self.jobs()[-1]["id"]

    def test_primeira_ponta_marca_e_o_commit_novo_sobe_no_staging(self):
        self.volta()
        self.assertEqual(self.jobs(), [])
        j = self.commit("b" * 40)
        [job] = self.jobs()
        self.assertEqual((job["status"], job["agent"], job["ticket"]["kind"]), ("running", "kubernetes", "deploy_kubernetes"))
        self.assertIsNotNone(job["driver"])
        self.assertEqual(self.k8s.imagem("acme-hml"), "ghcr.io/acme/api:" + "b" * 40)
        self.assertEqual(self.k8s.imagem("acme-prod"), "ghcr.io/acme/api:velha")
        self.assertEqual(self.k8s.patches[0][1], "application/strategic-merge-patch+json")
        self.volta()
        self.assertEqual(self.status(j), "running")  # o rollout anda
        self.k8s.terminar("acme-hml")
        self.volta()
        self.assertEqual(self.status(j), "awaiting_production")
        self.assertEqual(len(self.k8s.patches), 1)  # a produção espera

    def test_aprovada_a_mesma_imagem_sobe_na_producao(self):
        self.volta()
        j = self.commit("b" * 40)
        with self.assertRaises(HTTPException):
            dk.decidir(j, True, "ana")  # ainda no staging
        self.k8s.terminar("acme-hml")
        self.volta()
        dk.aprovar_producao(j, dk.Producao(aprovar=True, by="ana", nota="ok"))
        self.assertEqual(self.k8s.imagem("acme-prod"), "ghcr.io/acme/api:" + "b" * 40)
        self.assertEqual(self.status(j), "running")
        self.k8s.terminar("acme-prod")
        self.volta()
        self.assertEqual(self.status(j), "released")
        textos = [e["text"] for e in db.q("SELECT text FROM job_events WHERE job_id = %s ORDER BY id", j)]
        self.assertIn("Produção aprovada por ana: ok.", textos)
        self.assertTrue(any("de ghcr.io/acme/api:velha para" in t for t in textos))

    def test_recusa_e_pedido_superado(self):
        self.volta()
        j1 = self.commit("b" * 40)
        self.k8s.terminar("acme-hml")
        self.volta()
        j2 = self.commit("c" * 40)
        self.k8s.terminar("acme-hml")
        self.volta()
        self.assertEqual((self.status(j1), self.status(j2)), ("cancelled", "awaiting_production"))
        dk.decidir(j2, False, "ana", "não hoje")
        self.assertEqual(self.status(j2), "release_rejected")
        self.assertEqual(self.k8s.imagem("acme-prod"), "ghcr.io/acme/api:velha")

    def test_rollout_que_falha_e_o_retomar(self):
        self.volta()
        j = self.commit("b" * 40)
        self.k8s.terminar("acme-hml", falhar=True)
        self.volta()
        self.assertEqual(self.status(j), "release_failed")
        self.k8s.deps[("acme-hml", "acme", "api")]["status"]["conditions"] = []
        job = db.one("SELECT status, result, agent, ticket FROM jobs WHERE id = %s", j)
        self.assertTrue(dk.refazer(j, job))
        self.assertEqual(self.status(j), "running")
        self.assertEqual(len(self.k8s.patches), 2)
        self.assertFalse(dk.refazer(j, {"ticket": {"kind": "outro"}}))

    def test_sem_permissao_falha_dizendo_o_que_falta(self):
        self.volta()
        self.k8s.erro = 403
        j = self.commit("b" * 40)
        self.assertEqual(self.status(j), "release_failed")
        texto = db.one("SELECT text FROM job_events WHERE job_id = %s ORDER BY id DESC LIMIT 1", j)["text"]
        self.assertIn("get e patch em deployments", texto)

    def test_outra_mudanca_na_imagem_durante_o_rollout(self):
        self.volta()
        j = self.commit("b" * 40)
        self.k8s.deps[("acme-hml", "acme", "api")]["spec"]["template"]["spec"]["containers"][0]["image"] = "outra:1"
        self.volta()
        self.assertEqual(self.status(j), "release_failed")

    def test_adocao_nao_conduz_pelo_grafo(self):
        from app import conducao
        self.volta()
        j = self.commit("b" * 40)
        with mock.patch.object(conducao, "start") as start:
            conducao.adopt([{"id": j, "agent": "kubernetes", "ticket": {"kind": "deploy_kubernetes"}}])
        start.assert_not_called()

    def test_cadastro_do_cluster_confere_e_cifra_o_token(self):
        for p in self.patches[1:]:
            p.stop()
        from cryptography.fernet import Fernet
        with mock.patch.object(github, "_fernet", Fernet(Fernet.generate_key())), \
                mock.patch.object(kubernetes, "call", return_value={"gitVersion": "v1.31.0"}) as call:
            r = kubernetes.conectar_cluster(kubernetes.ClusterInput(name="acme-hml", server="https://k8s.acme:6443", token="segredo-longo-1"))
            self.assertEqual(r["versao"], "v1.31.0")
            self.assertEqual(call.call_args.args[1:3], ("GET", "/version"))
            row = db.one("SELECT config, secret FROM connections WHERE kind = 'kubernetes' AND name = 'acme-hml'")
            self.assertEqual(row["config"], {"server": "https://k8s.acme:6443"})
            self.assertNotIn(b"segredo-longo-1", bytes(row["secret"]))
            self.assertEqual(kubernetes.cluster("acme-hml")["token"], "segredo-longo-1")
            with self.assertRaises(HTTPException):
                kubernetes.conectar_cluster(kubernetes.ClusterInput(name="x1", server="https://k8s", token="t" * 12, ca="não é PEM"))


if __name__ == "__main__":
    unittest.main()

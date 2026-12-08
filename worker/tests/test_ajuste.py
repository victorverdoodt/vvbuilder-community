"""Ajuste adaptativo dos CPUs por passo (ajuste.py): a leitura do docker stats, a condutância e o modo aplicar."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vvbuilder_worker import ajuste, sandbox  # noqa: E402

LIVRE = {"load1": 4.0, "cpus": 12}
CHEIA = {"load1": 11.5, "cpus": 12}


def amostras(cores: float, n: int = 5, mb: float = 1500, lim: float = 6144):
    return [(cores, mb, lim)] * n


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for nome, valor in {"DATA": self.dir.name, "MODO": "observar", "LIMITES": "", "TETO": "0.85"}.items():
            p = mock.patch.object(ajuste, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(ajuste.carga, "cpus", return_value=12)
        p.start()
        self.addCleanup(p.stop)
        ajuste._estado.clear()
        ajuste._de_pe.clear()
        ajuste._carregado = False


class LeituraDoStats(unittest.TestCase):
    def test_cpu_e_memoria(self):
        cores, mb, lim = ajuste.ler_stats("198.50%|1.5GiB / 6GiB\n")
        self.assertAlmostEqual(cores, 1.985)
        self.assertAlmostEqual(mb, 1536)
        self.assertAlmostEqual(lim, 6144)

    def test_mib_e_lixo(self):
        self.assertAlmostEqual(ajuste.ler_stats("5%|512MiB / 2GiB")[1], 512)
        self.assertIsNone(ajuste.ler_stats("--|--"))
        self.assertIsNone(ajuste.ler_stats(""))


class Condutancia(Base):
    def test_no_teto_com_folga_engrossa(self):
        # O caso do DW3: o code a 198% de um teto de 2, a máquina de 12 com 4 em uso.
        ajuste.registrar("code", amostras(1.98), 2.0, host=LIVRE)
        self.assertGreater(ajuste.recomendar("code", 2.0), 2.0)

    def test_com_fila_engrossa_mais(self):
        ajuste.registrar("gates", amostras(1.98), 2.0, host=LIVRE)
        sem = ajuste._estado["gates"]["cpus"]
        ajuste._estado.clear()
        ajuste.registrar("gates", amostras(1.98), 2.0, fila={"na_fila": 3, "fila_s": 600}, host=LIVRE)
        self.assertGreater(ajuste._estado["gates"]["cpus"], sem)

    def test_maquina_cheia_segura(self):
        ajuste.registrar("code", amostras(1.98), 2.0, host=CHEIA)
        self.assertEqual(ajuste.recomendar("code", 2.0), 2.0)

    def test_ocioso_afina(self):
        # O critique esperando o modelo: 0,2 de 2 CPUs.
        for _ in range(4):
            ajuste.registrar("critique", amostras(0.2), 2.0, host=LIVRE)
        self.assertEqual(ajuste.recomendar("critique", 2.0), 0.5)

    def test_cresce_passo_a_passo_ate_o_teto_global(self):
        cpus = 2.0
        for _ in range(12):
            ajuste.registrar("gates", amostras(cpus * 0.99), cpus, fila={"na_fila": 2}, host=LIVRE)
            cpus = ajuste.recomendar("gates", cpus)
        self.assertEqual(cpus, 10.0)  # 0,85 × 12 = 10,2, em meios

    def test_faixa_do_dono(self):
        with mock.patch.object(ajuste, "LIMITES", "code,fix=1-4;gates=2-10"):
            self.assertEqual(ajuste.faixas()["fix"], (1.0, 4.0))
            for _ in range(10):
                ajuste.registrar("code", amostras(3.99), 4.0, fila={"na_fila": 5}, host=LIVRE)
            self.assertEqual(ajuste.recomendar("code", 4.0), 4.0)
            for _ in range(10):
                ajuste.registrar("gates", amostras(0.1), 2.0, host=LIVRE)
            self.assertEqual(ajuste.recomendar("gates", 2.0), 2.0)

    def test_os_outros_sandboxes_de_pe_descontam(self):
        ajuste._estado["gates"] = {"cpus": 8.0}
        ajuste._de_pe.update({1: 4.0, 2: 2.0})
        self.assertEqual(ajuste.recomendar("gates", 2.0, job_id=3), 4.0)  # 10,2 - 6
        self.assertEqual(ajuste.recomendar("gates", 2.0, job_id=1), 8.0)  # ele mesmo não conta

    def test_poucas_amostras_nao_mexem(self):
        self.assertIsNone(ajuste.registrar("code", amostras(1.98, n=2), 2.0, host=LIVRE))
        self.assertEqual(ajuste.recomendar("code", 2.0), 2.0)

    def test_desligado_nao_mede(self):
        with mock.patch.object(ajuste, "MODO", "0"):
            self.assertIsNone(ajuste.registrar("code", amostras(1.98), 2.0, host=LIVRE))
            self.assertEqual(ajuste.estado(), {"modo": "desligado"})

    def test_persiste_e_volta(self):
        ajuste.registrar("code", amostras(1.98, mb=3000), 2.0, host=LIVRE)
        c = ajuste._estado["code"]["cpus"]
        ajuste._estado.clear()
        ajuste._carregado = False
        self.assertEqual(ajuste.estado()["passos"]["code"]["cpus"], c)

    def test_estado_para_o_painel(self):
        log = []
        ajuste.registrar("code", amostras(1.98, mb=3000), 2.0, host=LIVRE, log=log.append)
        e = ajuste.estado()
        self.assertEqual(e["modo"], "observar")
        self.assertEqual(e["teto_cpus"], 10.2)
        p = e["passos"]["code"]
        self.assertEqual((p["limite"], p["uso_p90"], p["no_teto"]), (2.0, 1.98, 1))
        self.assertEqual(p["mem_recomendada_mb"], 4096)  # 3000 × 1,3 em blocos de 256
        self.assertIn("recomendo 2.5 no próximo", log[0])


class CasoDoJob416(Base):
    def test_regressao_ocioso_com_o_teto_cheio_nao_cai_a_meio_cpu(self):
        # No PC: o code usou 1,21 de 4 CPUs (p90) com outros sandboxes de pé somando o teto global, e o log recomendou
        # 0,5. O aprendido é o uso com folga; o aperto do teto aparece à parte e não passa abaixo do piso do code (2).
        ajuste._de_pe[99] = 10.0
        log = []
        ajuste.registrar("code", amostras(1.21), 4.0, host={"load1": 8.5, "cpus": 12}, log=log.append)
        self.assertIn("recomendo 3 no próximo", log[0])
        self.assertIn("daria 2 agora", log[0])
        self.assertEqual(ajuste.recomendar("code", 4.0), 2.0)

    def test_code_ocioso_para_no_piso(self):
        for _ in range(10):
            ajuste.registrar("code", amostras(0.3), 4.0, host=LIVRE)
        self.assertEqual(ajuste.recomendar("code", 4.0, teto=False), 2.0)

    def test_pico_lido_segura_a_queda(self):
        # p90 de 1 CPU, mas uma leitura a 3 (o jogo rodando): o alvo não fica abaixo do pico.
        ajuste.registrar("code", [(1.0, 1000, 6144)] * 19 + [(3.0, 1000, 6144)], 4.0, host=LIVRE)
        self.assertEqual(ajuste._estado["code"]["cpus"], 3.5)


class OcupacaoDaMaquina(Base):
    def test_proc_stat_entre_duas_leituras(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write("cpu  100 0 100 800 0 0 0 0 0 0\ncpu0 1 2 3 4\n")
        self.addCleanup(os.unlink, f.name)
        antes = ajuste.tempos_cpu(f.name)
        self.assertEqual(antes, (200, 1000))
        self.assertAlmostEqual(ajuste.ocupacao_entre(antes, (500, 1500)), 0.6)
        self.assertIsNone(ajuste.ocupacao_entre(antes, antes))
        self.assertIsNone(ajuste.tempos_cpu("/nao/existe"))

    def test_regressao_carga_acima_das_cpus_nao_passa_de_100(self):
        # No PC: "gates: usou 8.95 de 10 CPUs, máquina a 171%": a carga de 1 minuto (20,5 em 12 núcleos) conta quem
        # espera CPU e disco. Sem a leitura do /proc/stat, a ocupação fica limitada a 100%.
        log = []
        ajuste.registrar("gates", amostras(8.95), 10.0, host={"load1": 20.5, "cpus": 12}, log=log.append)
        self.assertEqual(ajuste._estado["gates"]["ocupacao"], 1.0)
        ajuste.registrar("critique", amostras(0.2), 2.0, host={"load1": 18, "cpus": 12, "ocupacao": 0.62}, log=log.append)
        self.assertEqual(ajuste._estado["critique"]["ocupacao"], 0.62)
        self.assertIn("CPU da máquina a 62%", log[-1])

    def test_ocupacao_medida_manda_na_folga(self):
        # A carga alta (disco) com a CPU folgada não segura o passo no teto.
        ajuste.registrar("gates", amostras(1.98), 2.0, host={"load1": 20, "cpus": 12, "ocupacao": 0.4})
        self.assertGreater(ajuste._estado["gates"]["cpus"], 2.0)

    def test_amostrador_mede_a_ocupacao(self):
        leituras = iter([(100, 1000), (400, 1500)])
        with mock.patch.object(ajuste, "tempos_cpu", lambda: next(leituras)):
            a = ajuste.Amostrador("c", 3, 2.0, rodar=lambda *a: subprocess.CompletedProcess(a, 1, "", ""), periodo=10).iniciar()
            a.parar()
        self.assertAlmostEqual(a.ocupacao, 0.6)


class NuncaDerruba(Base):
    def test_arquivo_estragado_nao_levanta(self):
        with open(os.path.join(self.dir.name, "ajuste.json"), "w") as f:
            f.write('{"code": {"cpus": "x", "mem_pico_mb": "y"}, "gates": {}, "fix": 3}')
        e = ajuste.estado()
        self.assertNotIn("erro", e)
        self.assertEqual(e["passos"]["code"]["recomendado"], 0)
        self.assertEqual(ajuste.recomendar("gates", 2.0), 2.0)

    def test_erro_no_estado_vira_campo(self):
        with mock.patch.object(ajuste, "_estado_painel", side_effect=RuntimeError("x")):
            self.assertEqual(ajuste.estado(), {"modo": "observar", "erro": "x"})

    def test_stats_que_falha_nao_para_o_passo(self):
        def rodar(*args):
            raise subprocess.TimeoutExpired("docker", 30)

        a = ajuste.Amostrador("c", 2, 2.0, rodar=rodar, periodo=0.01).iniciar()
        time.sleep(0.05)
        self.assertEqual(a.parar(), [])


class Aplicar(Base):
    def test_observar_nao_muda_o_limite(self):
        ajuste._estado["code"] = {"cpus": 4.0}
        self.assertEqual(ajuste.cpus_do_passo("code", "2", 7), "2")

    def test_aplicar_passa_ao_sandbox(self):
        ajuste._estado["code"] = {"cpus": 4.0}
        with mock.patch.object(ajuste, "MODO", "aplicar"):
            self.assertEqual(ajuste.cpus_do_passo("code", "2", 7), "4")
            self.assertEqual(ajuste.cpus_do_passo("plan", "2", 7), "2")  # passo sem medida fica com o configurado
            self.assertEqual(sandbox.limites("code", 7)[1], "4")

    def test_aplicar_faz_docker_update_mesmo_sem_limites_por_passo(self):
        ajuste._estado["gates"] = {"cpus": 6.0}
        chamadas = []

        def docker(*args, **kw):
            chamadas.append(args)
            return subprocess.CompletedProcess(args, 0, "running", "")

        with mock.patch.object(ajuste, "MODO", "aplicar"), mock.patch.object(sandbox, "docker", docker), \
                mock.patch.object(sandbox, "_POR_PASSO", {}), mock.patch.object(sandbox, "DATA", self.dir.name), \
                mock.patch.object(sandbox, "playwright_browsers"):
            sandbox.ensure(9, lambda _: None, step="gates")
        update = [a for a in chamadas if a[0] == "update"]
        self.assertEqual(len(update), 1)
        self.assertIn("6", update[0][update[0].index("--cpus") + 1])


class AplicarPorJob(Base):
    """Esteira nova regulador: o passo do projeto pede "ajuste": "aplicar" e só o job dele aplica."""

    def tearDown(self):
        ajuste._jobs_aplicando.clear()

    def test_o_job_que_pede_aplica_e_os_outros_observam(self):
        ajuste._estado["code"] = {"cpus": 4.0}
        ajuste.definir_job(7, "aplicar")
        self.assertEqual(ajuste.cpus_do_passo("code", "2", 7), "4")
        self.assertEqual(ajuste.cpus_do_passo("code", "2", 8), "2")
        ajuste.definir_job(7, None)
        self.assertEqual(ajuste.cpus_do_passo("code", "2", 7), "2")

    def test_desligado_no_worker_nao_aplica(self):
        ajuste._estado["code"] = {"cpus": 4.0}
        ajuste.definir_job(7, "aplicar")
        with mock.patch.object(ajuste, "MODO", "0"):
            self.assertEqual(ajuste.cpus_do_passo("code", "2", 7), "2")


class Amostragem(Base):
    def test_le_enquanto_roda_e_solta_ao_parar(self):
        def rodar(*args):
            return subprocess.CompletedProcess(args, 0, "150.00%|1GiB / 4GiB\n", "")

        a = ajuste.Amostrador("vvb-sbx-x-1", 1, 2.0, rodar=rodar, periodo=0.01).iniciar()
        self.assertEqual(ajuste._de_pe, {1: 2.0})
        fim = time.time() + 5
        while len(a.amostras) < 3 and time.time() < fim:
            time.sleep(0.01)
        lidas = a.parar()
        self.assertGreaterEqual(len(lidas), 3)
        self.assertAlmostEqual(lidas[0][0], 1.5)
        self.assertEqual(ajuste._de_pe, {})

    def test_serie_com_disco_e_sem_gpu(self):
        def rodar(*args):
            return subprocess.CompletedProcess(args, 0, "50.00%|512MiB / 4GiB|1.5MB / 300MB\n", "")

        with mock.patch.object(ajuste, "_nvidia", [None]):
            a = ajuste.Amostrador("vvb-sbx-x-2", 2, 2.0, rodar=rodar, periodo=0.01).iniciar()
            fim = time.time() + 5
            while len(a.serie) < 2 and time.time() < fim:
                time.sleep(0.01)
            a.parar()
        t, cpu, mb, disco, gpu, gpu_mb = a.serie[0]
        self.assertEqual((cpu, mb, disco, gpu, gpu_mb), (0.5, 512, 300.0, None, None))
        self.assertEqual(sandbox.medida(a.amostras, 2.0, 10, a)["serie"][0][2], 512)

    def test_gpu_soma_as_placas(self):
        with mock.patch.object(ajuste, "_nvidia", ["/usr/bin/nvidia-smi"]):
            r = ajuste.ler_gpu(lambda *a, **k: subprocess.CompletedProcess(a, 0, "40, 1000\n60, 3000\n", ""))
        self.assertEqual(r, (100.0, 4000.0))


if __name__ == "__main__":
    unittest.main()

"""A build herdada do passo code com o gerador numa pasta que sumiu reconfigura nos gates (cmake_velho.py)."""

import os
import shutil
import subprocess
import tempfile
import unittest

from vvbuilder_worker import cmake_velho


def _build(raiz: str, rel: str, linhas: list[str]) -> str:
    pasta = os.path.join(raiz, rel)
    os.makedirs(os.path.join(pasta, "CMakeFiles", "3.28.3"))
    os.makedirs(os.path.join(pasta, "CMakeFiles", "jogo.dir"))
    with open(os.path.join(pasta, "CMakeFiles", "jogo.dir", "main.o"), "w") as f:
        f.write("obj")
    with open(os.path.join(pasta, "CMakeCache.txt"), "w") as f:
        f.write("\n".join(linhas) + "\n")
    return pasta


class CmakeVelhoTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.ninja = os.path.join(self.d, "ninja")
        open(self.ninja, "w").close()
        self.log: list[str] = []

    def test_ferramenta_sumida_vai_para_a_do_path_ou_sai_e_os_objetos_ficam(self):
        pasta = _build(self.d, "build-recomp/m6-duelo", [
            "# comentário", "//Program used to build from build.ninja files.",
            "CMAKE_MAKE_PROGRAM:FILEPATH=/tmp/vbvenv-que-nao-existe/bin/sh",
            "//Linker", "CMAKE_LINKER:FILEPATH=/tmp/vbvenv-que-nao-existe/bin/ld-que-nao-ha-no-path",
            "CMAKE_C_COMPILER_AR:FILEPATH=/tmp/vbvenv-que-nao-existe/bin/ar-que-nao-ha",
            f"CMAKE_C_COMPILER:FILEPATH={self.ninja}", "MEU:BOOL=ON"])
        feitas = cmake_velho.limpar([self.d], self.log.append)
        self.assertEqual(feitas, [pasta])
        with open(os.path.join(pasta, "CMakeCache.txt")) as f:
            cache = f.read().splitlines()
        self.assertIn(f"CMAKE_MAKE_PROGRAM:FILEPATH={shutil.which('sh')}", cache)
        self.assertIn("MEU:BOOL=ON", cache)
        self.assertIn(f"CMAKE_C_COMPILER:FILEPATH={self.ninja}", cache)
        self.assertFalse([l for l in cache if "LINKER" in l or "Linker" in l or "COMPILER_AR" in l])
        self.assertFalse(os.path.exists(os.path.join(pasta, "CMakeFiles", "3.28.3")))
        self.assertTrue(os.path.exists(os.path.join(pasta, "CMakeFiles", "jogo.dir", "main.o")))
        self.assertIn("/tmp/vbvenv-que-nao-existe/bin/sh", self.log[0])

    @unittest.skipUnless(shutil.which("cmake") and shutil.which("ninja") and shutil.which("make") and shutil.which("cc"),
                         "sem cmake, ninja, make e cc")
    def test_cmake_build_sozinho_reconfigura_e_guarda_os_d(self):
        fonte, venv = os.path.join(self.d, "src"), os.path.join(self.d, "venv")
        os.makedirs(fonte), os.makedirs(venv)
        with open(os.path.join(fonte, "CMakeLists.txt"), "w") as f:
            f.write("cmake_minimum_required(VERSION 3.16)\nproject(t C)\noption(MEU \"x\" OFF)\n"
                    "if(NOT MEU)\nmessage(FATAL_ERROR \"perdeu o -D\")\nendif()\nadd_executable(t main.c)\n")
        with open(os.path.join(fonte, "main.c"), "w") as f:
            f.write("int main(void){return 0;}\n")
        for gerador, prog in (("Ninja", "ninja"), ("Unix Makefiles", "make")):
            build = os.path.join(self.d, "b-" + prog)
            shutil.copy(shutil.which(prog), os.path.join(venv, prog))
            r = lambda *a: subprocess.run(a, capture_output=True, text=True)  # noqa: E731
            self.assertEqual(r("cmake", "-S", fonte, "-B", build, "-G", gerador, "-DMEU=ON",
                               f"-DCMAKE_MAKE_PROGRAM={venv}/{prog}").returncode, 0)
            self.assertEqual(r("cmake", "--build", build).returncode, 0)
            os.remove(os.path.join(venv, prog))
            self.assertNotEqual(r("cmake", "--build", build).returncode, 0)  # o que o job 471 viu
            self.assertEqual(cmake_velho.limpar([self.d], self.log.append), [build])
            os.utime(os.path.join(fonte, "main.c"))
            fim = r("cmake", "--build", build)
            self.assertEqual(fim.returncode, 0, gerador + fim.stdout + fim.stderr)


    def test_build_com_as_ferramentas_no_lugar_fica(self):
        pasta = _build(self.d, "build", [f"CMAKE_MAKE_PROGRAM:FILEPATH={self.ninja}",
                                         "CMAKE_C_COMPILER_LAUNCHER:STRING=ccache",
                                         "ZLIB_LIBRARY:FILEPATH=/nao/existe/libz.so",
                                         "FOO_INCLUDE_DIR:PATH=FOO_INCLUDE_DIR-NOTFOUND"])
        self.assertEqual(cmake_velho.limpar([self.d, ""], self.log.append), [])
        self.assertTrue(os.path.exists(os.path.join(pasta, "CMakeCache.txt")))
        self.assertEqual(self.log, [])

    def test_nao_desce_alem_da_profundidade_nem_em_pasta_pulada(self):
        _build(self.d, "a/b/c/d/e/build", ["CMAKE_MAKE_PROGRAM:FILEPATH=/sumiu/ninja"])
        _build(self.d, "node_modules/x", ["CMAKE_MAKE_PROGRAM:FILEPATH=/sumiu/ninja"])
        self.assertEqual(cmake_velho.limpar([self.d], self.log.append), [])

    def test_raiz_que_nao_existe(self):
        self.assertEqual(cmake_velho.limpar([os.path.join(self.d, "nada")], self.log.append), [])


if __name__ == "__main__":
    unittest.main()

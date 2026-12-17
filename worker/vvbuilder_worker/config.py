"""As variáveis de ambiente do worker: a lista inteira, com o padrão e o que cada uma faz.

Só fica variável de operação: o que muda de uma instalação para outra (o sandbox da máquina, a rede de saída, a imagem,
os MCPs, um teto de custo). Sintonia (tempos, tetos, repetições) é constante no módulo que a usa, com o valor que
valia no compose e nas duas instalações (o PC e a OCI); quem quiser outra muda o código, com teste. O
`tests/test_config.py` confere que todo `VVBUILDER_*` que o worker lê está aqui, e só eles; `scripts/variaveis.py`
gera a referência.

As internas (`INTERNAS`) o worker passa ao sandbox ou ao MCP que ele mesmo abre: ninguém define na instalação.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Var:
    nome: str
    padrao: str
    descricao: str


VARIAVEIS = (
    Var("VVBUILDER_URL", "", "Endereço do orquestrador na máquina pareada pelo código (sem ele, o worker do Compose)"),
    Var("VVBUILDER_SANDBOX", "auto", "Modo do sandbox dos passos (auto, docker...; veja sandbox.py)"),
    Var("VVBUILDER_SANDBOX_RUNTIME", "", "runsc liga o gVisor; vazio é o runc"),
    Var("VVBUILDER_SANDBOX_IMAGE", "", "Imagem dos sandboxes (padrão: a do worker)"),
    Var("VVBUILDER_WORKER_IMAGE", "vvbuilder-worker:dev", "Imagem do worker, quando o sandbox não diz outra"),
    Var("VVBUILDER_SANDBOX_ATTACH", "", "Contêiner de rede do worker ligado à rede de cada job"),
    Var("VVBUILDER_SANDBOX_GATEWAY_HOST", "", "Nome do portão visto do sandbox"),
    Var("VVBUILDER_SANDBOX_VOLUME", "", "Volume do /data do worker, montado nos sandboxes"),
    Var("VVBUILDER_SANDBOX_MEMORY", "6g", "Memória do sandbox de cada passo"),
    Var("VVBUILDER_SANDBOX_CPUS", "2", "CPUs do sandbox de cada passo"),
    Var("VVBUILDER_SANDBOX_LIMITES", "", "Memória/CPUs por passo: plan,critique=1.5g/0.5;gates=4g/2"),
    Var("VVBUILDER_SANDBOX_MAX", "", "Teto de sandboxes ao mesmo tempo na máquina (vazio: pela memória)"),
    Var("VVBUILDER_SANDBOX_FORWARD", "", "O que chega pelo loopback do sandbox (o Control Plane e o IdP do tenant)"),
    Var("VVBUILDER_STEP_TIMEOUT_S", "", "Teto de um passo (vazio: 1800 s por execução do agente com as continuações, mais 10 min)"),
    Var("VVBUILDER_PASSOS_DA_MEMORIA", "code,fix,gates,evidence,oracle", "Passos que reservam a memória do item"),
    Var("VVBUILDER_AJUSTE", "observar", "Ajuste de CPUs por passo: observar, aplicar ou 0"),
    Var("VVBUILDER_DISCO_FOLGA_GB", "", "Livre abaixo disso, o worker não pega passo (vazio: 30 GB ou 15% do disco)"),
    Var("VVBUILDER_BUILD_CACHE_GB", "20", "Teto do build cache do Docker na faxina"),
    Var("VVBUILDER_EGRESS_ALLOW", "", "Hosts que o agente e os gates alcançam além dos registros de pacotes (*.dominio vale)"),
    Var("VVBUILDER_GATEWAY_ORIGINS", "", "Provedor para outro endpoint: anthropic=https://llm.empresa.com,openai=..."),
    Var("VVBUILDER_EXTERNAL_IMAGES", "", "Imagens que a rodada externa pode rodar (padrões com *)"),
    Var("VVBUILDER_EXTERNAL_EGRESS", "", "Hosts que a rodada externa alcança"),
    Var("VVBUILDER_MCPS", "", "MCPs externos do worker (vazio: os do catálogo que a imagem tem; veja mcps.py)"),
    Var("VVBUILDER_MODELO_RESERVA", "", "Troca do modelo recusado pelo provedor: de=para, por vírgula (vazio: a do DeepSeek no Go)"),
    Var("VVBUILDER_ORACULO", "1", "0 desliga o serviço do oráculo de projeto"),
    Var("VVBUILDER_VISAO_MODELO", "claude-haiku-5-5", "Modelo do MCP visao"),
    Var("VVBUILDER_VISAO_TETO", "150", "Teto de chamadas do MCP visao por passo"),
    Var("VVBUILDER_SAMPLES", "/opt/vvbuilder/samples", "Os exemplos da imagem (ENV do Dockerfile)"),
)

INTERNAS = frozenset({
    "VVBUILDER_ARCH", "VVBUILDER_BAIXADOS", "VVBUILDER_BUILD_CACHE", "VVBUILDER_CADERNO", "VVBUILDER_CONFIG_CLI", "VVBUILDER_CODIGO_RAIZ",
    "VVBUILDER_CODIGO_URL", "VVBUILDER_CANAL_URL", "VVBUILDER_RELAY_URL", "VVBUILDER_CANAL_RAIZ", "VVBUILDER_WEB_URL", "VVBUILDER_AMBIENTE_URL", "VVBUILDER_ENTRADA", "VVBUILDER_GATEWAY_BASE", "VVBUILDER_GATEWAY_PORT", "VVBUILDER_IN",
    "VVBUILDER_INSIDE_SANDBOX", "VVBUILDER_NAVEGADOR_RAIZ", "VVBUILDER_ORACULO_URL", "VVBUILDER_OUT", "VVBUILDER_PAIRING",
    "VVBUILDER_PREPARO", "VVBUILDER_PREPARO_SAIDA", "VVBUILDER_SANDBOX_DATA_HOST", "VVBUILDER_TENANT_PONTE_PORT",
    "VVBUILDER_KIT_RAIZ", "VVBUILDER_KIT_REGRA", "VVBUILDER_VAGAS", "VVBUILDER_VERIFICAR_RAIZ", "VVBUILDER_VISAO_RAIZ", "VVBUILDER_VISAO_URL",
    "VVBUILDER_MIDIA_RAIZ", "VVBUILDER_AUDIO_RAIZ", "VVBUILDER_AUDIO_URL",
})

NOMES = frozenset(v.nome for v in VARIAVEIS)

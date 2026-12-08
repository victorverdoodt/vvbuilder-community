"""As variáveis de ambiente do orquestrador: a lista inteira, com o padrão e o que cada uma faz.

Só fica variável de operação: o que muda de uma instalação para outra (os endereços, as chaves, o registro das máquinas,
o que liga ou desliga uma parte da esteira, um teto de custo). Sintonia (intervalos, tetos, repetições) é constante no
módulo que a usa, com o valor que valia no compose e nas duas instalações (o PC e a OCI). O
`tests/test_config.py` confere que todo `VVBUILDER_*` que o orquestrador lê está aqui, e só eles;
`scripts/variaveis.py` gera a referência.

As chaves dos caminhos de conflito dos projetos (ADIANTAR_CONFLITOS, JUNTAR_COM_GATES, VEZ_POR_ARQUIVO,
PROJETO_VEZ_CONFLITOS, PROJETO_RESOLVER_CONFLITO) ficam até a decisão de cada uma (B2 do plano): ligar de vez ou sair.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# As variáveis das máquinas pareadas (mTLS e registro da imagem) só existem com a nuvem (nuvem.py, extensoes.py).
NUVEM = (Path(__file__).parent / "nuvem.py").exists()


@dataclass(frozen=True)
class Var:
    nome: str
    padrao: str
    descricao: str
    nuvem: bool = False


_TODAS = (
    Var("VVBUILDER_PUBLIC_URL", "http://localhost:8090", "Endereço do painel no navegador (o GitHub volta para cá)"),
    Var("VVBUILDER_SECRET_KEY", "", "Chave que cifra as credenciais das conexões (o ./setup.sh gera)"),
    Var("VVBUILDER_MTLS_URL", "", "Canal mTLS das máquinas (padrão: o host do PUBLIC_URL na MTLS_PORT)", nuvem=True),
    Var("VVBUILDER_MTLS_PORT", "8443", "Porta do canal mTLS", nuvem=True),
    Var("VVBUILDER_MTLS_HOSTS", "", "Nomes a mais no certificado do canal mTLS", nuvem=True),
    Var("VVBUILDER_PKI_DIR", "/tmp/vvbuilder-pki", "Pasta dos certificados do canal mTLS", nuvem=True),
    Var("VVBUILDER_WORKER_IMAGE", "vvbuilder-worker:dev", "Imagem do worker que as máquinas extras baixam", nuvem=True),
    Var("VVBUILDER_REGISTRY_USER", "", "Usuário de leitura do registro da imagem, para as máquinas", nuvem=True),
    Var("VVBUILDER_REGISTRY_PASSWORD", "", "Senha desse usuário", nuvem=True),
    Var("VVBUILDER_REPLICA", "", "Nome desta réplica (padrão: o hostname)"),
    Var("VVBUILDER_GITHUB_WEBHOOKS", "auto", "Webhooks do GitHub App: auto (com PUBLIC_URL público), on ou off"),
    Var("VVBUILDER_AVISOS_URL", "", "Webhook que recebe os avisos do vigia e o job parado que chama o dono"),
    Var("VVBUILDER_OPS_LABEL", "vvbuilder-operacao", "Etiqueta das issues de operação"),
    Var("VVBUILDER_EMBEDDING", "on", "off desliga o embedding local (a memória fica só por palavras)"),
    Var("VVBUILDER_EMBEDDING_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", "Modelo do embedding local"),
    Var("VVBUILDER_PRECOS", "", "Preços a mais por modelo, em JSON: {\"modelo\": [entrada, cache lido, cache gravado, saída]}"),
    Var("VVBUILDER_RETENCAO_DIAS", "2", "Dias que a pasta de um job encerrado fica no volume"),
    Var("VVBUILDER_STEP_TIMEOUT_S", "", "Quanto o orquestrador espera um passo (vazio: o do worker mais 5 min)"),
    Var("VVBUILDER_PASSOS_DA_MEMORIA", "code,fix,gates,evidence,oracle", "Passos que reservam a memória do item"),
    Var("VVBUILDER_NUCLEO", "auto", "O núcleo sobe as decisões provadas sozinho (auto) ou só diz o que faria (sombra)"),
    Var("VVBUILDER_LEVES_PREFEREM", "", "Máquinas que os passos leves preferem"),
    Var("VVBUILDER_PROJETO_PARALELO_MAX", "4", "Teto de itens de projeto ao mesmo tempo (1 a 32)"),
    Var("VVBUILDER_PROJETO_APROVACAO", "sem_importantes", "Aprovação padrão dos itens de projeto"),
    Var("VVBUILDER_ESTEIRA_NOVA", "", "Partes da esteira nova ligadas em todos os projetos (lista)"),
    Var("VVBUILDER_ARQUIVOS_DO_GERENTE", "", "Arquivos que o gerente do projeto escreve (padrões), resolvidos com a principal no conflito"),
    Var("VVBUILDER_CONDUTOR", "0", "Condutor: 0, observar ou aplicar"),
    Var("VVBUILDER_CONDUTOR_AGENTE", "", "Agente do condutor"),
    Var("VVBUILDER_CONDUTOR_TETO_USD", "", "Teto de custo do condutor por dia"),
    Var("VVBUILDER_AUTOAJUSTE", "0", "Autoajuste: 0, observar ou aplicar"),
    Var("VVBUILDER_ADIANTAR_CONFLITOS", "1", "0 desliga o adiantar o conflito dos itens de projeto"),
    Var("VVBUILDER_JUNTAR_COM_GATES", "1", "0 desliga o juntar com a principal junto com os gates"),
    Var("VVBUILDER_VEZ_POR_ARQUIVO", "1", "0 desliga a vez no merge por arquivo"),
    Var("VVBUILDER_PROJETO_VEZ_CONFLITOS", "2", "Conflitos seguidos antes de o item esperar a vez"),
    Var("VVBUILDER_PROJETO_RESOLVER_CONFLITO", "1", "0 desliga o job de conflito dos itens de projeto"),
)

VARIAVEIS = tuple(v for v in _TODAS if NUVEM or not v.nuvem)
NOMES = frozenset(v.nome for v in VARIAVEIS)

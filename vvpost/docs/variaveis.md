## Variáveis de ambiente

Gerado por `scripts/variaveis.py` dos registros `config.py`: 53 variáveis de operação. Tempos, tetos e repetições são constantes no código.

### Orquestrador

| Variável | Padrão | O que faz |
|---|---|---|
| `VVBUILDER_PUBLIC_URL` | `http://localhost:8090` | Endereço do painel no navegador (o GitHub volta para cá) |
| `VVBUILDER_SECRET_KEY` | — | Chave que cifra as credenciais das conexões (o ./setup.sh gera) |
| `VVBUILDER_REPLICA` | — | Nome desta réplica (padrão: o hostname) |
| `VVBUILDER_GITHUB_WEBHOOKS` | `auto` | Webhooks do GitHub App: auto (com PUBLIC_URL público), on ou off |
| `VVBUILDER_AVISOS_URL` | — | Webhook que recebe os avisos do vigia e o job parado que chama o dono |
| `VVBUILDER_OPS_LABEL` | `vvbuilder-operacao` | Etiqueta das issues de operação |
| `VVBUILDER_EMBEDDING` | `on` | off desliga o embedding local (a memória fica só por palavras) |
| `VVBUILDER_EMBEDDING_MODEL` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | Modelo do embedding local |
| `VVBUILDER_PRECOS` | — | Preços a mais por modelo, em JSON: {"modelo": [entrada, cache lido, cache gravado, saída]} |
| `VVBUILDER_RETENCAO_DIAS` | `2` | Dias que a pasta de um job encerrado fica no volume |
| `VVBUILDER_STEP_TIMEOUT_S` | — | Quanto o orquestrador espera um passo (vazio: o do worker mais 5 min) |
| `VVBUILDER_PASSOS_DA_MEMORIA` | `code,fix,gates,evidence,oracle` | Passos que reservam a memória do item |
| `VVBUILDER_NUCLEO` | `auto` | O núcleo sobe as decisões provadas sozinho (auto) ou só diz o que faria (sombra) |
| `VVBUILDER_LEVES_PREFEREM` | — | Máquinas que os passos leves preferem |
| `VVBUILDER_PROJETO_PARALELO_MAX` | `4` | Teto de itens de projeto ao mesmo tempo (1 a 32) |
| `VVBUILDER_PROJETO_APROVACAO` | `sem_importantes` | Aprovação padrão dos itens de projeto |
| `VVBUILDER_ESTEIRA_NOVA` | — | Partes da esteira nova ligadas em todos os projetos (lista) |
| `VVBUILDER_ARQUIVOS_DO_GERENTE` | — | Arquivos que o gerente do projeto escreve (padrões), resolvidos com a principal no conflito |
| `VVBUILDER_CONDUTOR` | `0` | Condutor: 0, observar ou aplicar |
| `VVBUILDER_CONDUTOR_AGENTE` | — | Agente do condutor |
| `VVBUILDER_CONDUTOR_TETO_USD` | — | Teto de custo do condutor por dia |
| `VVBUILDER_AUTOAJUSTE` | `0` | Autoajuste: 0, observar ou aplicar |
| `VVBUILDER_ADIANTAR_CONFLITOS` | `1` | 0 desliga o adiantar o conflito dos itens de projeto |
| `VVBUILDER_JUNTAR_COM_GATES` | `1` | 0 desliga o juntar com a principal junto com os gates |
| `VVBUILDER_VEZ_POR_ARQUIVO` | `1` | 0 desliga a vez no merge por arquivo |
| `VVBUILDER_PROJETO_VEZ_CONFLITOS` | `2` | Conflitos seguidos antes de o item esperar a vez |
| `VVBUILDER_PROJETO_RESOLVER_CONFLITO` | `1` | 0 desliga o job de conflito dos itens de projeto |

### Worker

| Variável | Padrão | O que faz |
|---|---|---|
| `VVBUILDER_URL` | — | Endereço do orquestrador na máquina pareada pelo código (sem ele, o worker do Compose) |
| `VVBUILDER_SANDBOX` | `auto` | Modo do sandbox dos passos (auto, docker...; veja sandbox.py) |
| `VVBUILDER_SANDBOX_RUNTIME` | — | runsc liga o gVisor; vazio é o runc |
| `VVBUILDER_SANDBOX_IMAGE` | — | Imagem dos sandboxes (padrão: a do worker) |
| `VVBUILDER_WORKER_IMAGE` | `vvbuilder-worker:dev` | Imagem do worker, quando o sandbox não diz outra |
| `VVBUILDER_SANDBOX_ATTACH` | — | Contêiner de rede do worker ligado à rede de cada job |
| `VVBUILDER_SANDBOX_GATEWAY_HOST` | — | Nome do portão visto do sandbox |
| `VVBUILDER_SANDBOX_VOLUME` | — | Volume do /data do worker, montado nos sandboxes |
| `VVBUILDER_SANDBOX_MEMORY` | `6g` | Memória do sandbox de cada passo |
| `VVBUILDER_SANDBOX_CPUS` | `2` | CPUs do sandbox de cada passo |
| `VVBUILDER_SANDBOX_LIMITES` | — | Memória/CPUs por passo: plan,critique=1.5g/0.5;gates=4g/2 |
| `VVBUILDER_SANDBOX_MAX` | — | Teto de sandboxes ao mesmo tempo na máquina (vazio: pela memória) |
| `VVBUILDER_SANDBOX_FORWARD` | — | O que chega pelo loopback do sandbox (o Control Plane e o IdP do tenant) |
| `VVBUILDER_STEP_TIMEOUT_S` | — | Teto de um passo (vazio: 1800 s por execução do agente com as continuações, mais 10 min) |
| `VVBUILDER_PASSOS_DA_MEMORIA` | `code,fix,gates,evidence,oracle` | Passos que reservam a memória do item |
| `VVBUILDER_AJUSTE` | `observar` | Ajuste de CPUs por passo: observar, aplicar ou 0 |
| `VVBUILDER_DISCO_FOLGA_GB` | — | Livre abaixo disso, o worker não pega passo (vazio: 30 GB ou 15% do disco) |
| `VVBUILDER_BUILD_CACHE_GB` | `20` | Teto do build cache do Docker na faxina |
| `VVBUILDER_EGRESS_ALLOW` | — | Hosts que o agente e os gates alcançam além dos registros de pacotes (*.dominio vale) |
| `VVBUILDER_GATEWAY_ORIGINS` | — | Provedor para outro endpoint: anthropic=https://llm.empresa.com,openai=... |
| `VVBUILDER_EXTERNAL_IMAGES` | — | Imagens que a rodada externa pode rodar (padrões com *) |
| `VVBUILDER_EXTERNAL_EGRESS` | — | Hosts que a rodada externa alcança |
| `VVBUILDER_MCPS` | — | MCPs externos do worker (vazio: os do catálogo que a imagem tem; veja mcps.py) |
| `VVBUILDER_MODELO_RESERVA` | — | Troca do modelo recusado pelo provedor: de=para, por vírgula (vazio: a do DeepSeek no Go) |
| `VVBUILDER_ORACULO` | `1` | 0 desliga o serviço do oráculo de projeto |
| `VVBUILDER_VISAO_MODELO` | `claude-haiku-5-5` | Modelo do MCP visao |
| `VVBUILDER_VISAO_TETO` | `150` | Teto de chamadas do MCP visao por passo |
| `VVBUILDER_SAMPLES` | `/opt/vvbuilder/samples` | Os exemplos da imagem (ENV do Dockerfile) |

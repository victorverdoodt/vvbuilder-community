## Modo local: a esteira numa máquina só, com o VVPost community

Para uma pessoa rodar o VVBuilder no próprio computador, sem o tenant do VVPost Enterprise: o
`docker-compose.local.yml` sobe só o banco, o orquestrador (com o painel) e o worker. Precisa do Docker e do
[vvpost-community](https://github.com/victorverdoodt/vvpost-community) como pasta irmã (ou em `VVPOST_CORE_DIR` no
`.env`).

```sh
git clone https://github.com/victorverdoodt/vvpost-community ../vvpost-community
./setup.sh --local          # cria o .env com as quatro senhas do modo local; as chaves das CLIs são opcionais
docker compose -f docker-compose.local.yml up -d --build
```

O painel abre em http://localhost:8090 (`VVBUILDER_PORT` no `.env` para outra porta). Depois: as chaves dos agentes no
`.env` (ou no painel), **Conexões → Conectar GitHub** e o repositório, como na instalação completa.

### O que muda em relação à instalação completa

| | Instalação completa (`docker-compose.yml`) | Modo local (`docker-compose.local.yml`) |
| --- | --- | --- |
| Repositórios | vvbuilder, vvpost-community e vvpost-enterprise | vvbuilder e vvpost-community |
| Serviços | banco, orquestrador, worker, Keycloak, Control Plane, Execution Runner, tenant-setup (Langfuse opcional) | banco, orquestrador, worker |
| Cenários do contrato | no Execution Runner, com os segredos do broker | no CLI do VVPost dentro do sandbox do job (`steps.contract_local`), com os segredos do ambiente |
| MCP do VVPost para os agentes | entra no tenant: política do agente e trilha de cada chamada | modo restrito, sem tenant |
| Auditoria central | trilha encadeada por hash no Control Plane | não há; o painel guarda os passos e os logs |
| Sandbox dos agentes | um contêiner por job, sem chaves e sem internet, saída pelo portão do worker | o mesmo |
| Kit de PS1 | opcional (`VVBUILDER_KIT_PS1=1`) | o mesmo |

O worker do modo local é construído com `ENTERPRISE=nao` (o estágio do módulo Enterprise fica vazio e o
`VVPOST_ENTERPRISE_MODULE` vai vazio) e roda com `TENANT_ENABLED=false`. O sandbox liga a rede de cada job ao próprio
contêiner do worker (`VVBUILDER_SANDBOX_ATTACH=vvbuilder-local-worker-1`, o portão pelo nome `worker`), já que não há o
`tenant-net`. Os nomes seguem o `name: vvbuilder-local` do arquivo: o modo local não divide volumes nem imagens
(`vvbuilder-worker:local`) com uma instalação completa na mesma máquina, mas usa as mesmas portas, então só um dos dois
fica de pé por vez.

O GitHub continua sendo de onde vêm as issues e para onde vão os PRs. Em `localhost` o GitHub App nasce sem webhook e o
VVBuilder consulta as issues; para testar sem conta, o perfil `dev` sobe o GitHub simulado
(`docker compose -f docker-compose.local.yml --profile dev up -d`, com `GITHUB_URL=http://localhost:8095` e
`GITHUB_API_URL=http://fake-github:8095/api/v3` no `.env`; veja [Testar sem conta no GitHub](#testar-sem-conta-no-github)).

Os ajustes finos (faixas do worker, autoajuste, condutor, Langfuse, VVCloud, máquinas extras) ficam só no
`docker-compose.yml`; o modo local passa as chaves dos agentes e os limites do sandbox. Quem precisa de mais passa para
a instalação completa.

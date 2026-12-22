# Verificações de desenvolvimento

Atualize juntos o VVPost, o plugin VVBuilder, o orquestrador e os workers. O plugin usa 42 comandos.
Instale o kit de worker do plugin Security para usar os controles. O worker tem acesso ao daemon
Docker e deve ser tratado como privilegiado; o código do projeto não: o build e os contêineres da
prévia e do teste do Dockerfile rodam no gVisor. Instale o runsc no Docker da máquina do worker
(`runsc install` e reinicie o Docker). Sem ele, a prévia e o teste falham com o aviso.

## Conversa

Em uma conversa de edição entre turnos, selecione **Testar segurança** ou **Testar Dockerfile**.
No MCP, chame `vvbuilder_verify` com o identificador da conversa e os campos necessários.

```json
{"id": 9, "security": true, "container": true, "review": true}
```

A chamada agenda os testes. Aguarde o resultado na conversa antes de corrigir ou tentar de novo.
Os controles obrigatórios do projeto continuam valendo. Sem seleção no projeto, security usa
a análise básica dos arquivos aplicáveis. O resultado indisponível não equivale a aprovação.

## Esteira

Em Configuração → Esteira, escolha os controles e a severidade. Por padrão estão desligados.
A severidade vale para baseline e os scanners. Controles individuais são obrigatórios.
O worker executa os controles depois dos testes. Se a segurança falhar, o build é pulado.
Em Correção de segurança escolha agente, instruções, skills e aprovação. A correção usa as permissões
e o limite de tentativas da Correção. Sem kit ou sem arquivos aplicáveis, resolva a configuração
e retome. A entrega repete os controles sobre o commit que será enviado.

## Imagem temporária

Use Dockerfile na raiz com HEALTHCHECK CMD. O contexto vem do Git, sem links nem submódulos.
Arquivos .env e alguns nomes comuns de credenciais são excluídos. Nunca versione segredos.
O worker baixa as imagens base do FROM e do COPY --from= no Docker da máquina e as entrega ao
build, que roda num BuildKit descartável no gVisor, sem rede e sem acesso ao host. Escreva
FROM imagem [AS nome], sem opções nem variáveis. RUN fica sem rede, portanto prepare dependências
na imagem ou no projeto. O teste roda no gVisor com UID 65532, sem portas publicadas, sem acesso ao socket,
com 512 MiB, uma CPU e 128 processos. O worker observa a saúde por cerca de 30 segundos
e tenta remover contêiner e imagem ao terminar. Os limites de execução não limitam o build.
Se houver compose.yaml, compose.yml, docker-compose.yml ou docker-compose.yaml, o worker valida
e inicia os serviços para o teste, removendo-os depois. Só use um desses arquivos.

## Ambiente na conversa

Abra Ambiente → Abrir prévia. Use Estado da prévia para consultar o endereço HTTP no host do Docker.
A prévia pertence ao projeto, cliente e worker. Outra conversa do mesmo projeto nesse worker acessa
a mesma instância. O host reserva uma porta local aleatória. Em um worker remoto esse endereço
é local à máquina remota. O aplicativo precisa escutar em 0.0.0.0 na porta interna.

No MCP use vvbuilder_environment com id da conversa de edição, action start, port (8080) e minutes
(60 por padrão, entre 5 e 1440). Consulte action result após cada operação. Use status, logs,
follow (até 20 segundos), stop, restart e destroy. Start retoma serviços parados. Para aplicar mudanças
no código, remova e abra novamente. Destroy descarta todos os dados da prévia. A limpeza verifica o prazo
a cada minuto enquanto o worker está ativo. Parar não renova o prazo e dados em tmpfs se perdem na parada.
Oculte segredos na própria aplicação. A filtragem de logs é parcial.

O worker interpreta um subconjunto de Compose. Um serviço usa build: . e HEALTHCHECK no Dockerfile.
Até cinco auxiliares podem usar redis:7-alpine, postgres:16-alpine, python:3.12-slim ou alpine:3.
São aceitos depends_on em lista, command em lista, environment em mapa sem segredos e expose com uma porta.
A dependência ordena a inicialização. A aplicação deve repetir conexões enquanto o banco inicia.
Não há montagem do host, interpolação de variáveis ou portas externas. Os nomes dos serviços
resolvem por /etc/hosts (cada serviço tem endereço fixo na rede privada), não pelo DNS do Docker. PostgreSQL usa trust na rede
privada do teste. Use apenas dados descartáveis. O proxy local usa python:3.12-slim.

Exemplo para uma API que utiliza Redis em cache:6379

~~~yaml
services:
  api:
    build: .
    expose: [8080]
    depends_on: [cache]
    environment:
      REDIS_HOST: cache
  cache:
    image: redis:7-alpine
~~~

Para baixar dependências durante RUN, use o VVPost 0.5.62-beta ou posterior e o plugin VVBuilder 0.46.5
ou posterior. Em Configuração → Instalação, marque Rede durante o build, salve e confirme a montagem.
Recrie o worker quando não houver trabalho em andamento. Desmarque e repita para revogar.
Em instalações manuais, a imagem personalizada pode incluir /etc/vvbuilder/allow-build-network. Isto permite acesso de rede durante o build de todos
os projetos desse worker. Reserve essa opção a projetos confiáveis em um host dedicado.

Num Docker sem gVisor (Docker Desktop), quem roda só o próprio código pode incluir
/etc/vvbuilder/preview-on-host na imagem do worker: o build volta ao Docker da máquina e os
contêineres ao runtime padrão, sem o isolamento. Não use essa opção com código de terceiros.

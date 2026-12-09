# Control plane do VVBuilder: orquestração (LangGraph + checkpointer no Postgres), API e painel.
FROM python:3.12-slim-trixie
WORKDIR /app
# O git monta a principal dos repositórios do VVPost (app/principal_vvpost.py): o backlog e o merge dos projetos sem GitHub.
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# O modelo de embedding dos jobs parecidos (app/embedding.py) vem na imagem: baixado aqui, no build, e lido só do disco
# com o contêiner de pé. Outro modelo: --build-arg EMBEDDING_MODEL=... (o fastembed precisa conhecer o nome).
ARG EMBEDDING_MODEL=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
ENV VVBUILDER_EMBEDDING_MODEL=${EMBEDDING_MODEL} FASTEMBED_CACHE_PATH=/opt/fastembed
RUN python -c "import os; from fastembed import TextEmbedding; TextEmbedding(os.environ['VVBUILDER_EMBEDDING_MODEL'], cache_dir=os.environ['FASTEMBED_CACHE_PATH'])" \
 && chmod -R a+rX /opt/fastembed
COPY app ./app
RUN useradd --create-home --uid 10003 vvbuilder && mkdir -p /data/anexos && chown vvbuilder /data/anexos
USER vvbuilder
ENV PYTHONUNBUFFERED=1
# 8090: painel e API; 8443: canal mTLS das máquinas pareadas (app/serve.py)
EXPOSE 8090 8443
CMD ["python", "-m", "app.iniciar"]

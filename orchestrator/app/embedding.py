"""Embedding local do texto dos jobs, para achar jobs parecidos pelo sentido (memory.similar), no próprio orquestrador.

O modelo é pequeno e multilíngue (ONNX pelo fastembed, sem GPU nem PyTorch) e vem na imagem do orquestrador, baixado no
build: com o contêiner de pé, nenhum texto sai para fora. Sem o modelo, com VVBUILDER_EMBEDDING=off ou com qualquer
falha ao carregar, embed() devolve None e a busca de jobs parecidos fica só na busca de texto do Postgres.
"""

from __future__ import annotations

import os
import threading

from . import db

MODEL = os.environ.get("VVBUILDER_EMBEDDING_MODEL") or "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
CACHE = os.environ.get("FASTEMBED_CACHE_PATH") or None
TEXT_MAX = 2000

_lock = threading.Lock()
_model = None
_failed = False


def enabled() -> bool:
    return (os.environ.get("VVBUILDER_EMBEDDING") or "on").lower() not in ("off", "0", "false", "não", "nao")


def _load():
    global _model, _failed
    with _lock:
        if _model is None and not _failed:
            try:
                from fastembed import TextEmbedding

                _model = TextEmbedding(MODEL, cache_dir=CACHE, local_files_only=bool(CACHE))
            except Exception as e:  # sem o pacote, sem o modelo na imagem, sem memória
                _failed = True
                db.log("memory", f"embedding {MODEL} indisponível, jobs parecidos só pela busca de texto: {e}", "warn")
    return _model


def embed(texts: list[str]) -> list[list[float]] | None:
    """Um vetor por texto, ou None quando o embedding está desligado ou não carregou."""
    if not enabled() or not texts:
        return None
    model = _load()
    if model is None:
        return None
    try:
        return [[float(x) for x in v] for v in model.embed([t[:TEXT_MAX] for t in texts])]
    except Exception as e:
        db.log("memory", f"embedding falhou: {e}", "warn")
        return None


def literal(vector: list[float]) -> str:
    """O vetor no formato de texto do pgvector ('[0.1,0.2,...]'), para um parâmetro com ::vector."""
    return "[" + ",".join(f"{x:.6f}" for x in vector) + "]"

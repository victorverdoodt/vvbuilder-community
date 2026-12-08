"""O ponto de entrada da imagem (python -m app.iniciar): o servidor da extensão, quando a nuvem registra um
(extensoes.servir: 8090 e a porta mTLS), ou o uvicorn na 8090."""

from __future__ import annotations

import uvicorn

from . import extensoes
from .main import app


def main() -> None:
    extensoes.carregar()
    if extensoes.servir is not None:
        extensoes.servir()
        return
    uvicorn.run(app, host="0.0.0.0", port=8090, access_log=False)


if __name__ == "__main__":
    main()

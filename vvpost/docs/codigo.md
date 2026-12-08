## Onde está cada coisa

O mapa sai do código a cada geração do documento: uma linha por pasta, com os arquivos dela. Arquivo `.py` tem no
máximo 40 KB (o gate `forma` do `vvbuilder.json`); o que passa disso se divide por fluxo, com o original como fachada
que importa de volta o que saiu (`graph.py` e os `grafo_*.py`, `projetos.py` e os `projetos_*.py`, `esteira.py` e os
`esteira_*.py`, `steps.py` e os `passo_*.py`). Na fachada, o código movido chama os vizinhos por `graph.X`, e um teste
que troca `graph.X` troca para todos.

### Orquestrador

{{> codemap orchestrator}}

### Worker

{{> codemap worker}}

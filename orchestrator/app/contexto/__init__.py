"""O contexto de cada passo, bloco a bloco: o que entra no prompt, quanto custa em tokens e o que o agente usou.

Três partes: medir (blocos.py), agregar (api.py) e o replay de contexto (replay.py). Nada aqui chama modelo nem muda o prompt que a
esteira manda.
"""

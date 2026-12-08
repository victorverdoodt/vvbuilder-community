"""O guia de revisão do diff no job e no PR (o worker faz em guia.py, depois do Revisor que aprova).

O passo critique leva "guia" com quem escreve o guia: o mesmo modelo barato que confere os bloqueantes
(grafo_revisao.verificador). O resultado vem em result.critique.guia, o painel mostra na aba Guia da execução e o corpo do
PR leva o passeio num bloco recolhido, com o código dos trechos enquanto couber em PR_MAX caracteres.
"""

from __future__ import annotations

import os

LIGADO = True
# O corpo do PR no GitHub vai até 65.536 caracteres; o guia fica com uma parte, e sem o código quando não cabe.
PR_MAX = 20000

ATENCAO = {"troca": "uma troca", "contrato": "um contrato", "produto": "produto", "risco": "um risco aceito",
           "acessibilidade": "acessibilidade"}
LINGUAGEM = {".py": "python", ".ts": "ts", ".tsx": "tsx", ".js": "js", ".jsx": "jsx", ".cs": "csharp", ".go": "go",
             ".rs": "rust", ".java": "java", ".kt": "kotlin", ".sql": "sql", ".yaml": "yaml", ".yml": "yaml", ".json": "json",
             ".md": "markdown", ".css": "css", ".html": "html", ".sh": "bash", ".tf": "hcl"}


def pedido(job: dict, who: dict) -> dict:
    """O "guia" do passo critique: quem escreve o guia, o verificador barato; sem ler as regras, o próprio Revisor."""
    if not LIGADO:
        return {}
    from . import grafo_revisao
    try:
        return {"guia": grafo_revisao.verificador(job, who)}
    except Exception:  # noqa: BLE001 - o guia não derruba o pedido da revisão
        return {"guia": {k: who[k] for k in ("agent", "model") if who.get(k)}}


def _cerca(codigo: str) -> str:
    maior, atual = 0, 0
    for c in codigo:
        atual = atual + 1 if c == "`" else 0
        maior = max(maior, atual)
    return "`" * max(3, maior + 1)


def _texto(g: dict, com_codigo: bool) -> str:
    partes = []
    for n, p in enumerate(g.get("paradas") or [], 1):
        linhas = [f"#### {n}. {p.get('titulo') or ''}", "", str(p.get("resumo") or "")]
        if at := p.get("atencao"):
            linhas += ["", f"> **Olhe com atenção ({ATENCAO.get(at.get('tipo'), at.get('tipo'))}):** {at.get('nota') or ''}"]
        for t in p.get("trechos") or []:
            linhas += ["", f"`{t['arquivo']}:{t['inicio']}-{t['fim']}` {t.get('legenda') or ''}".rstrip()]
            if com_codigo and t.get("codigo"):
                cerca = _cerca(t["codigo"])
                linhas += [cerca + LINGUAGEM.get(os.path.splitext(t["arquivo"])[1].lower(), ""), t["codigo"], cerca]
        if p.get("arquivos"):
            linhas += [""] + [f"- `{a['arquivo']}`" + (f": {a['nota']}" if a.get("nota") else "") for a in p["arquivos"]]
        partes.append("\n".join(linhas))
    return "\n\n".join(partes)


def markdown(g: dict | None) -> str:
    """O guia no corpo do PR, recolhido: sem guia, nada."""
    if not isinstance(g, dict) or not g.get("paradas"):
        return ""
    corpo = _texto(g, True)
    if len(corpo) > PR_MAX:
        corpo = _texto(g, False)[:PR_MAX]
    n = len(g["paradas"])
    return (f"\n\n<details><summary><b>Guia de revisão</b>: {n} parada{'s' if n > 1 else ''} pela mudança, na ordem de leitura"
            "</summary>\n\n" + corpo + "\n\n</details>")

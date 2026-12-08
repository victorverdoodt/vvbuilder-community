"""Limpeza do que vai para uma issue: o VVCloud já limpa os avisos (Redact.cs), e o VVBuilder limpa de novo antes de
escrever a issue, inclusive o texto que o agente escreveu. Issue não leva dado de pessoa (CPF, e-mail, telefone),
credencial, nem os valores que o Postgres repete no DETAIL e no STATEMENT."""

from __future__ import annotations

import re

_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(\.[\w-]+)+\b")
_DOCUMENT = re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b|\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b")
_PHONE = re.compile(r"(\+?55\s?)?\(?\b\d{2}\)?\s?9?\d{4}[-\s]\d{4}\b")
_TOKEN = re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+|\b(?i:bearer|basic)\s+[\w\-.~+/=]{8,}")
_CREDENTIAL = re.compile(r"(?i)\b(password|passwd|senha|secret|segredo|token|apikey|api_key|access_key|secret_key)\b(\s*[=:]\s*|\"\s*:\s*\")[^\s;,&\"']+")
_PG_VALUES = re.compile(r"\)=\([^)]*\)|(?i:(failing row contains|parameters?:?))\s*\([^)]*\)")
_EF_PARAMETERS = re.compile(r"(?i)parameters=\[[^\]]*\]")
_SQL_LITERAL = re.compile(r"'(?:[^']|'')*'|(?<![\w$])-?\d+(\.\d+)?\b")
_PG_STATEMENT = re.compile(r"(?im)^(.*\b(?:STATEMENT|QUERY|CONTEXT):\s*)(.*)$")


def text(value: str | None) -> str:
    if not value:
        return value or ""
    s = _PG_STATEMENT.sub(lambda m: m.group(1) + _SQL_LITERAL.sub("?", m.group(2)), value)
    s = _PG_VALUES.sub(lambda m: ")=(…)" if m.group(0).startswith(")=(") else f"{m.group(1)} (…)", s)
    s = _EF_PARAMETERS.sub("Parameters=[…]", s)
    s = _TOKEN.sub("[token]", s)
    s = _CREDENTIAL.sub(lambda m: m.group(1) + m.group(2) + "[segredo]", s)
    s = _EMAIL.sub("[e-mail]", s)
    s = _DOCUMENT.sub("[documento]", s)
    return _PHONE.sub("[telefone]", s)

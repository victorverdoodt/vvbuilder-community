// Lê a resposta do Revisor e devolve os findings do contrato do ReviewBench (AGENT_CONTRACT.md).

/** O último objeto JSON com "findings" no texto (pode vir com texto ou cerca de código em volta). */
export function lastFindingsJson(text) {
  let best = null;
  for (let start = text.indexOf("{"); start !== -1; start = text.indexOf("{", start + 1)) {
    const end = closing(text, start);
    if (end === -1) continue;
    try {
      const value = JSON.parse(text.slice(start, end + 1));
      if (value && Array.isArray(value.findings)) best = value;
    } catch { /* não era JSON: segue */ }
  }
  return best;
}

// O fim do objeto que começa em start, contando chaves fora de strings.
function closing(text, start) {
  let depth = 0, inString = false, escaped = false;
  for (let i = start; i < text.length; i++) {
    const c = text[i];
    if (inString) {
      if (escaped) escaped = false;
      else if (c === "\\") escaped = true;
      else if (c === "\"") inString = false;
    } else if (c === "\"") inString = true;
    else if (c === "{") depth++;
    else if (c === "}" && --depth === 0) return i;
  }
  return -1;
}

/** O texto que o modelo escreveu num `opencode run --format json` (eventos "text", um por linha). */
export function opencodeText(stdout) {
  const parts = [];
  for (const line of stdout.split(/\r?\n/)) {
    if (!line.trim().startsWith("{")) continue;
    try {
      const event = JSON.parse(line);
      if (event.type === "text" && typeof event.part?.text === "string") parts.push(event.part.text);
    } catch { /* linha que não é evento */ }
  }
  return parts.join("\n");
}

/** A sessão do OpenCode (sessionID dos eventos), para continuar a conversa depois do tempo esgotado. */
export function opencodeSession(stdout) {
  for (const line of stdout.split(/\r?\n/)) {
    if (!line.trim().startsWith("{")) continue;
    try {
      const id = JSON.parse(line).sessionID;
      if (typeof id === "string" && id) return id;
    } catch { /* linha que não é evento */ }
  }
  return null;
}

/**
 * Normaliza os achados: caminho relativo ao repositório, linhas inteiras dentro do arquivo, sem repetidos, no máximo max.
 * lineCount(file) devolve o número de linhas do arquivo no head, ou null quando ele não existe (o achado sai).
 */
export function toFindings(raw, producer, lineCount, { repo = "/work/repo", max = 15 } = {}) {
  const prefix = repo.replace(/\/+$/, "") + "/";
  const seen = new Set();
  const findings = [];
  for (const item of raw?.findings ?? []) {
    if (!item || typeof item !== "object") continue;
    let file = String(item.file ?? "").trim().replace(/\\/g, "/");
    if (file.startsWith(prefix)) file = file.slice(prefix.length);
    file = file.replace(/^(\.\/|\/)+/, "");
    // Caminho copiado do diff ("b/src/x.ts").
    if (/^[ab]\//.test(file) && lineCount(file) == null) file = file.slice(2);
    const message = String(item.message ?? "").replace(/\s+/g, " ").trim();
    const lines = file ? lineCount(file) : null;
    if (!file || !message || lines == null) continue;
    const last = Math.max(1, lines);
    let start = clamp(item.start_line ?? item.line, last);
    let end = clamp(item.end_line ?? start, last);
    if (end < start) [start, end] = [end, start];
    const key = `${file}:${start}:${message.slice(0, 60)}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const finding = { file, start_line: start, end_line: end, message, producer };
    // A categoria só serve ao agente (a verificação de security) e sai antes de gravar: não está no contrato.
    if (typeof item.category === "string") Object.defineProperty(finding, "category", { value: item.category.toLowerCase().trim() });
    findings.push(finding);
    if (findings.length >= max) break;
  }
  return findings;
}

function clamp(value, last) {
  const n = Math.trunc(Number(value));
  return Number.isFinite(n) && n >= 1 ? Math.min(n, last) : 1;
}

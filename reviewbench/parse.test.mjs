// node --test reviewbench/parse.test.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import { lastFindingsJson, opencodeSession, opencodeText, toFindings } from "./parse.mjs";

const files = { "src/pool.ts": 50, "README.md": 3 };
const lineCount = (f) => files[f] ?? null;

test("pega o último JSON com findings, mesmo com texto e cerca de código em volta", () => {
  const text = 'Vou ler {"x": 1}.\n```json\n{"findings": [{"file": "a", "message": "s {com chave}"}]}\n```\n'
    + 'Final:\n{"findings": [{"file": "src/pool.ts", "start_line": 3, "message": "b"}]}';
  assert.equal(lastFindingsJson(text).findings[0].file, "src/pool.ts");
  assert.equal(lastFindingsJson("sem json nenhum"), null);
});

test("junta só os eventos de texto do opencode run --format json", () => {
  const out = [
    JSON.stringify({ type: "step_start", part: {} }),
    JSON.stringify({ type: "text", part: { text: "olá" } }),
    "lixo",
    JSON.stringify({ type: "tool_use", part: { tool: "bash" } }),
    JSON.stringify({ type: "text", part: { text: '{"findings": []}' } }),
  ].join("\n");
  assert.equal(opencodeText(out), 'olá\n{"findings": []}');
});

test("normaliza caminho e linhas, tira o arquivo que não existe, repetido e vazio", () => {
  const raw = { findings: [
    { file: "/work/repo/src/pool.ts", start_line: 45, end_line: 42, message: "Race  condition\n on conns." },
    { file: "b/src/pool.ts", start_line: 45, end_line: 42, message: "Race condition on conns." },
    { file: "./README.md", line: 99, message: "Typo." },
    { file: "nao/existe.ts", start_line: 1, message: "x" },
    { file: "src/pool.ts", start_line: "abc", message: "" },
  ] };
  assert.deepEqual(toFindings(raw, "rev", lineCount), [
    { file: "src/pool.ts", start_line: 42, end_line: 45, message: "Race condition on conns.", producer: "rev" },
    { file: "README.md", start_line: 3, end_line: 3, message: "Typo.", producer: "rev" },
  ]);
});

test("respeita o máximo de achados", () => {
  const raw = { findings: Array.from({ length: 30 }, (_, i) => ({ file: "src/pool.ts", start_line: i + 1, message: `m${i}` })) };
  assert.equal(toFindings(raw, "rev", lineCount, { max: 15 }).length, 15);
});

test("acha a sessão nos eventos do opencode", () => {
  const out = ["lixo", JSON.stringify({ type: "step_start", sessionID: "ses_1", part: {} }), JSON.stringify({ type: "text", sessionID: "ses_1" })].join("\n");
  assert.equal(opencodeSession(out), "ses_1");
  assert.equal(opencodeSession("nada"), null);
});

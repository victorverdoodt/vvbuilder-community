// O Revisor do VVBuilder como agente do ReviewBench (AGENT_CONTRACT.md do review-bench/ReviewBench): roda o OpenCode
// sobre o pull request montado em /work/repo e grava os findings em RB_OUT. As chaves chegam pelo ambiente, nunca pela imagem.
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { lastFindingsJson, opencodeSession, opencodeText, toFindings } from "./parse.mjs";

const env = process.env;
for (const name of ["RB_NWO", "RB_PR_NUMBER", "RB_BASE", "RB_HEAD", "RB_OUT"]) {
  if (!env[name]) { console.error(`agent: falta ${name}`); process.exit(2); }
}
const repo = env.RB_REPO ?? "/work/repo";
const agent = env.RB_AGENT ?? "vvbuilder-revisor";
// Modelos grátis do OpenCode Zen; o segundo só entra quando o primeiro não responde no formato.
const models = [env.RB_CONFIG_MODEL ?? "opencode/deepseek-v4.1-flash-free", env.RB_CONFIG_FALLBACK ?? "opencode/glm-5.3-flash-free"]
  .filter((m, i, all) => m && m !== "none" && all.indexOf(m) === i);
const max = Number(env.RB_CONFIG_MAX_FINDINGS ?? 30);
const diffMax = Number(env.RB_CONFIG_DIFF_MAX ?? 60000);
// O ReviewBench dá 30 min por PR; o OpenCode para antes, para sobrar tempo da segunda tentativa e da escrita.
const timeoutMs = Number(env.RB_CONFIG_TIMEOUT_SECONDS ?? 840) * 1000;
// Esgotado o tempo sem o JSON, a mesma sessão recebe um pedido curto para responder com o que já conferiu.
const finalizeMs = Number(env.RB_CONFIG_FINALIZE_SECONDS ?? 120) * 1000;
// Segunda passada (RB_CONFIG_PASSES=2): outra sessão, só nas categorias que a primeira costuma deixar passar, sabendo o
// que já foi apontado. O tempo dela sai do total do PR: RB_CONFIG_SECOND_SECONDS (padrão 360) mais o fechamento.
const passes = Number(env.RB_CONFIG_PASSES ?? 2);
// Verificação de security (RB_CONFIG_VERIFY_SECURITY=1): uma sessão curta confere só os achados de security, os que mais
// erram (precisão de 20 a 40% nas variantes 1 e 2), e os que ela não confirma saem.
const verifySecurity = (env.RB_CONFIG_VERIFY_SECURITY ?? "1") === "1";
const verifyMs = Number(env.RB_CONFIG_VERIFY_SECONDS ?? 180) * 1000;
const secondMs = Number(env.RB_CONFIG_SECOND_SECONDS ?? 360) * 1000;
const FINALIZE = "Time is up: stop exploring and do not run any more commands. Using only what you have already checked, "
  + "answer now with the JSON object described before ({\"findings\": [...]}) and nothing after it. If you verified nothing, answer {\"findings\": []}.";

let pr = {};
try { pr = JSON.parse(readFileSync(env.RB_PR_JSON ?? "/work/pr/pr.json", "utf8")); } catch { /* sem pr.json: só o diff */ }
let diff = "";
try { diff = readFileSync(env.RB_DIFF ?? "/work/pr/diff.patch", "utf8"); } catch { /* lê pelo git */ }
const template = readFileSync(new URL("./prompt.md", import.meta.url), "utf8");
// Uma passada só sobre o modelo: um {{diff}} escrito na descrição do PR não vira o diff.
const buildPrompt = (limit, { focus = "", ms = timeoutMs } = {}) => template.replace(/\{\{(max|minutes|focus|title|body|diff)\}\}/g, (_, key) => ({
  max: String(max),
  minutes: String(Math.max(1, Math.floor(ms / 60000))),
  focus,
  title: pr.title || `${env.RB_NWO}#${env.RB_PR_NUMBER}`,
  body: (pr.body || "(no description)").slice(0, 8000),
  diff: !diff ? `(read it with git diff ${env.RB_BASE}...${env.RB_HEAD})`
    : diff.length <= limit ? diff
    : diff.slice(0, limit) + `\n… (diff cut at ${limit} characters: read the rest with git diff ${env.RB_BASE}...${env.RB_HEAD})`,
})[key]);
// O prompt vai como um argumento só, e o Linux recusa argumento acima de 128 KiB: corta o diff até caber.
function fit(options) {
  let limit = diffMax, prompt = buildPrompt(limit, options);
  while (Buffer.byteLength(prompt) > 120000 && limit > 1000) prompt = buildPrompt(limit = Math.floor(limit * 0.8), options);
  return { prompt, limit };
}
// Com duas passadas, a primeira fica só nos defeitos que bloqueiam o merge: o prompt amplo numa passada só achou mais
// low e qualidade, mas perdeu high (recall de 64 para 45% na variante 1).
const FIRST = `This is the first of two passes. Spend it only on categories 1 to 3 (correctness, security, reliability and
performance): the defects that should block the merge, high and medium first. A second reviewer covers categories 4 to 7
and minor issues after you, so do not spend time on them. Go through every changed file and trace each risky change to its
callers before reporting.

`;
const { prompt, limit } = fit(passes >= 2 ? { focus: FIRST } : {});

// Configuração só desta execução: sem atualização, sem compartilhar, só leitura (o mesmo papel do passo critique na esteira).
const configPath = "/tmp/opencode.revisor.json";
// Pelo VVBuilder (reviewbench/gerador), cada provedor vem pelo portão do worker (VVBUILDER_GATEWAY_BASE), com o token do
// job no lugar da chave: o mesmo mapa de gateway.opencode_providers.
const gateway = (env.VVBUILDER_GATEWAY_BASE ?? "").replace(/\/+$/, "");
const providers = gateway ? Object.fromEntries(Object.entries({
  anthropic: "/anthropic/v1", openai: "/openai/v1", google: "/gemini/v1beta", openrouter: "/openrouter/api/v1", deepseek: "/deepseek/v1",
}).map(([name, path]) => [name, { options: { baseURL: gateway + path } }])) : {};
// O modelo escolhido entra no provedor mesmo que o catálogo embutido do OpenCode não o conheça (sem models.dev pelo portão).
for (const model of models) {
  const [name, ...rest] = model.split("/");
  if (providers[name] && rest.length) providers[name].models = { ...providers[name].models, [rest.join("/")]: { name: rest.join("/"), tool_call: true } };
}
writeFileSync(configPath, JSON.stringify({
  $schema: "https://opencode.ai/config.json",
  autoupdate: false,
  share: "disabled",
  ...(gateway ? { provider: providers } : {}),
  // O título da sessão sai do modelo pequeno: o mesmo do Revisor, para não chamar outro modelo (nem outro provedor).
  small_model: models[0],
  // external_directory: o diff e o prompt ficam em /tmp; sem isso o OpenCode recusa a leitura sozinho e o modelo não responde.
  permission: { edit: "deny", bash: "allow", webfetch: "deny", external_directory: "allow" },
  tools: { webfetch: false, edit: false, write: false, patch: false, todowrite: false, todoread: false },
}));

// As sessões do OpenCode desta execução ficam numa pasta só dela: o --continue do fechamento retoma esta revisão, e não a
// de outro PR que rode ao lado (o gerador roda vários).
const firstHome = mkdtempSync(join(tmpdir(), "revisor-"));
function run(cmd, args, limitMs = timeoutMs, dataHome = firstHome) {
  return new Promise((resolve) => {
    const started = Date.now();
    const child = spawn(cmd, args, { cwd: repo, env: { ...env, OPENCODE_CONFIG: configPath, XDG_DATA_HOME: dataHome }, stdio: ["ignore", "pipe", "pipe"] });
    let stdout = "", timedOut = false;
    const timer = setTimeout(() => { timedOut = true; child.kill("SIGTERM"); }, limitMs);
    const done = (r) => { clearTimeout(timer); resolve({ ...r, stdout, timedOut, seconds: Math.round((Date.now() - started) / 1000) }); };
    child.stdout.on("data", (d) => { stdout += d; });
    child.stderr.on("data", (d) => process.stderr.write(d));
    child.on("error", (error) => done({ status: -1, error: error.message }));
    child.on("close", (status, signal) => done({ status, signal }));
  });
}

const lineCache = new Map();
function lineCount(file) {
  if (!lineCache.has(file)) {
    const path = join(repo, file);
    let n = null;
    if (!file.split("/").includes("..") && existsSync(path) && statSync(path).isFile()) {
      const text = readFileSync(path, "utf8");
      n = text.split("\n").length - (text.endsWith("\n") ? 1 : 0);
    }
    lineCache.set(file, n);
  }
  return lineCache.get(file);
}

function write(findings) {
  writeFileSync(env.RB_OUT, JSON.stringify({
    pr: { repo: `https://github.com/${env.RB_NWO}`, pr_number: Number(env.RB_PR_NUMBER), base: env.RB_BASE, head: env.RB_HEAD },
    agent,
    findings,
  }, null, 2));
}

console.error(`agent: model=${models[0]} fallback=${models[1] ?? "none"} max_findings=${max} diff_max=${diffMax} timeout_seconds=${timeoutMs / 1000} finalize_seconds=${finalizeMs / 1000} passes=${passes} verify_security=${verifySecurity}`);
console.error(`agent: ${env.RB_NWO}#${env.RB_PR_NUMBER}, diff de ${diff.length} caracteres (${Math.min(diff.length, limit)} no prompt)`);
const describe = (r) => `${r.timedOut ? "tempo esgotado" : `saída ${r.status ?? r.signal}`} em ${r.seconds} s${r.error ? ` (${r.error})` : ""}`;

// Uma sessão de revisão: devolve o JSON de findings ou null. Esgotado o tempo sem o JSON, a mesma sessão, com o que o
// modelo já leu, recebe o pedido de fechamento; sem evento ainda (parado no primeiro passo), é a última sessão da pasta.
async function review(model, text, ms, home, label) {
  const result = await run("opencode", ["run", "--format", "json", "--model", model, text], ms, home);
  const out = opencodeText(result.stdout);
  const raw = lastFindingsJson(out);
  if (raw) { console.error(`agent: ${label} ${model}: ${raw.findings.length} achado(s) (${describe(result)})`); return raw; }
  console.error(`agent: ${label} ${model}: ${describe(result)} sem o JSON de findings; fim da resposta: ${out.slice(-300)}`);
  if (finalizeMs <= 0) return null;
  const session = opencodeSession(result.stdout);
  const last = await run("opencode", ["run", "--format", "json", "--model", model, ...(session ? ["--session", session] : ["--continue"]), FINALIZE], finalizeMs, home);
  const closing = lastFindingsJson(opencodeText(last.stdout));
  console.error(`agent: ${label} ${model}: fechamento da sessão ${closing ? `com ${closing.findings.length} achado(s)` : "sem o JSON"} (${describe(last)})`);
  return closing;
}

const SECOND = (first) => `This is the second pass over the same pull request. Another reviewer already reported the findings
listed below; do not repeat them, even reworded. Spend this pass on what a first pass usually leaves out: API and
architecture (4), testing (5), maintainability (6), documentation and accessibility (7), and minor issues of any category
that deserve a "low". Every changed file counts, including tests, docs, configuration and the less risky ones. Report
only new issues, each checked against the code; if you find none, answer {"findings": []}.

Already reported:
${first.map((f) => `- ${f.file}:${f.start_line}-${f.end_line}: ${f.message.slice(0, 200)}`).join("\n") || "- (nothing)"}

`;

const VERIFY = (items) => `You are checking security findings that another reviewer reported on the pull request below. Most
reported security issues turn out to be wrong: the input is not attacker controlled, it is validated or escaped elsewhere,
the code path is not reachable, or the issue existed before this change. For each finding, open the code and trace the
input from where it enters to where it is used. Confirm it only if you can name the concrete input and the path, and the
change introduced or exposed it; otherwise reject it. Do not report anything new.

${items.map((f, i) => `${i + 1}. ${f.file}:${f.start_line}-${f.end_line}: ${f.message}`).join("\n")}

Pull request: ${pr.title || `${env.RB_NWO}#${env.RB_PR_NUMBER}`}. The diff is git diff ${env.RB_BASE}...${env.RB_HEAD}.

End your answer with a single JSON object and nothing after it:
{"findings": [{"id": 1, "verdict": "confirmed" | "rejected", "reason": "one sentence"}]}`;

// Devolve os achados sem os de security que a verificação não confirmou; sem resposta da verificação, ficam todos.
async function verify(model, findings) {
  const security = findings.filter((f) => f.category === "security");
  if (!security.length) return findings;
  const raw = await review(model, VERIFY(security), verifyMs, mkdtempSync(join(tmpdir(), "revisor-")), "verificação");
  if (!raw) return findings;
  const confirmed = new Set(raw.findings.filter((v) => String(v?.verdict).toLowerCase() === "confirmed").map((v) => Number(v.id)));
  const dropped = new Set(security.filter((_, i) => !confirmed.has(i + 1)));
  console.error(`agent: verificação confirmou ${security.length - dropped.size} de ${security.length} achado(s) de security`);
  return findings.filter((f) => !dropped.has(f));
}

for (const model of models) {
  const raw = await review(model, prompt, timeoutMs, firstHome, "passada 1");
  if (!raw) continue;
  let findings = toFindings(raw, agent, lineCount, { repo, max });
  if (passes >= 2 && findings.length < max) {
    const extra = await review(model, fit({ focus: SECOND(findings), ms: secondMs }).prompt, secondMs, mkdtempSync(join(tmpdir(), "revisor-")), "passada 2");
    if (extra) {
      // A segunda passada recebeu a lista e não deve repetir; o que ainda cai nas mesmas linhas do mesmo arquivo é tratado
      // como repetido (reescrito com outras palavras), e o resto entra até o teto.
      const more = toFindings(extra, agent, lineCount, { repo, max }).filter((n) => !findings.some((f) => f.file === n.file
        && n.start_line <= f.end_line && f.start_line <= n.end_line));
      findings = [...findings, ...more].slice(0, max);
      console.error(`agent: passada 2 somou ${more.length} achado(s)`);
    }
  }
  if (verifySecurity) findings = await verify(model, findings);
  write(findings);
  console.error(`agent: ${findings.length} achado(s) válido(s) com ${model}`);
  process.exit(0);
}
// Nenhum modelo respondeu: falha o PR para o ReviewBench tentar de novo (RB_ATTEMPT); na última tentativa, sem achados, para
// uma resposta perdida não derrubar a rodada inteira (o placar é tudo ou nada).
if (Number(env.RB_ATTEMPT ?? 1) >= Number(env.RB_CONFIG_ATTEMPTS ?? 2)) {
  write([]);
  console.error("agent: sem resposta válida na última tentativa; grava findings vazio");
  process.exit(0);
}
process.exit(1);

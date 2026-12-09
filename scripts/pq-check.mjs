#!/usr/bin/env node
// Quem já negocia a troca de chaves híbrida pós-quântica (X25519MLKEM768) no TLS: a fase 0 do plano de criptografia
// pós-quântica (vvpost-enterprise, docs/core/planos/criptografia-pos-quantica.md). Precisa de Node 22.20+ ou 24.5+, que
// trazem o OpenSSL 3.5.
//
//   node scripts/pq-check.mjs <url|host:porta>...   servidores: o handshake só com o grupo híbrido passa?
//   node scripts/pq-check.mjs --python [python3]    clientes: o Python desta máquina (o do worker) oferece o híbrido?
//   node scripts/pq-check.mjs --servir <porta>      servidor TLS que só aceita o híbrido, para testar outro cliente;
//                                                   escreve "porta N" quando está ouvindo (0 = qualquer porta livre)
//   --json                                          o resultado em JSON (fumaça, inventário)
//
// Um servidor mTLS que pede certificado (a porta 8443 do orquestrador) recusa sem certificado depois da troca de chaves:
// "certificate required" ainda prova que o grupo híbrido foi aceito.
import { execFileSync, spawn } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import tls from "node:tls";

export const HIBRIDO = "X25519MLKEM768";
const TIMEOUT_MS = 8000;

function alvo(texto) {
  const url = /^[a-z]+:\/\//i.test(texto) ? new URL(texto) : new URL(`https://${texto}`);
  return { host: url.hostname.replace(/^\[|\]$/g, ""), port: Number(url.port || 443) };
}

function handshake({ host, port }, ecdhCurve) {
  return new Promise((ok) => {
    const s = tls.connect({ host, port, servername: /^[\d.:]+$/.test(host) ? undefined : host, ecdhCurve, rejectUnauthorized: false, minVersion: "TLSv1.3" });
    const fim = (r) => { s.destroy(); ok(r); };
    s.setTimeout(TIMEOUT_MS, () => fim({ ok: false, erro: "tempo esgotado" }));
    s.once("secureConnect", () => fim({ ok: true, protocolo: s.getProtocol() }));
    s.once("error", (e) => fim(/certificate required|alert number 116/i.test(e.message) ? { ok: true, protocolo: "TLSv1.3", mtls: true } : { ok: false, erro: e.message }));
  });
}

export async function conferirServidor(texto) {
  const a = alvo(texto);
  const pq = await handshake(a, HIBRIDO);
  if (pq.ok) return { alvo: texto, hibrido: true, mtls: !!pq.mtls };
  const classico = await handshake(a, "X25519:prime256v1");
  return { alvo: texto, hibrido: false, alcanca: classico.ok, erro: classico.ok ? undefined : classico.erro };
}

/** Certificado autoassinado descartável (o servidor de teste não autentica nada). */
function certificado() {
  const pasta = mkdtempSync(join(tmpdir(), "pq-check-"));
  try {
    execFileSync("openssl", ["req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "1", "-subj", "/CN=localhost",
      "-keyout", join(pasta, "k.pem"), "-out", join(pasta, "c.pem")], { stdio: "ignore" });
    return { key: readFileSync(join(pasta, "k.pem")), cert: readFileSync(join(pasta, "c.pem")) };
  } finally {
    rmSync(pasta, { recursive: true, force: true });
  }
}

/** Servidor que só aceita o grupo híbrido: o cliente que conecta oferece X25519MLKEM768. */
export function servir(porta, aoConectar = () => {}) {
  const servidor = tls.createServer({ ...certificado(), ecdhCurve: HIBRIDO, minVersion: "TLSv1.3" }, (s) => { aoConectar(s); s.end("ok\n"); });
  servidor.on("tlsClientError", () => {});
  return new Promise((ok) => servidor.listen(porta, "127.0.0.1", () => ok(servidor)));
}

const CLIENTE_PY = `
import socket, ssl, sys
c = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT); c.check_hostname = False; c.verify_mode = ssl.CERT_NONE
try:
    with c.wrap_socket(socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=8)) as s:
        s.recv(8)
    print("ok", ssl.OPENSSL_VERSION)
except Exception as e:
    print("falhou", ssl.OPENSSL_VERSION, e)
`;

export async function conferirPython(python = "python3") {
  const servidor = await servir(0);
  try {
    const saida = await new Promise((ok) => {
      let t = "";
      const p = spawn(python, ["-c", CLIENTE_PY, String(servidor.address().port)]);
      p.stdout.on("data", (d) => (t += d));
      p.on("error", (e) => ok(`falhou ? ${e.message}`));
      p.on("close", () => ok(t.trim()));
    });
    const [, openssl] = /^(?:ok|falhou) (.*?OpenSSL [\d.]+[^ ]*|\S+)/.exec(saida) ?? [];
    return { alvo: `${python} (cliente)`, hibrido: saida.startsWith("ok"), openssl: openssl ?? saida };
  } finally {
    servidor.close();
  }
}

async function main(args) {
  const json = args.includes("--json");
  const resto = args.filter((a) => a !== "--json");
  if (resto[0] === "--servir") {
    const servidor = await servir(Number(resto[1] ?? 0), (s) => console.log(`cliente ${s.remoteAddress} negociou ${HIBRIDO}`));
    console.log(`porta ${servidor.address().port}`);
    return;
  }
  const resultados = [];
  if (resto[0] === "--python") resultados.push(await conferirPython(resto[1]));
  else for (const a of resto) resultados.push(await conferirServidor(a));
  if (!resultados.length) {
    console.error("uso: pq-check.mjs <url|host:porta>... | --python [python3] | --servir <porta> [--json]");
    process.exitCode = 2;
    return;
  }
  if (json) console.log(JSON.stringify({ openssl: process.versions.openssl, resultados }, null, 2));
  else for (const r of resultados) {
    const como = r.hibrido ? `híbrido (${HIBRIDO})${r.mtls ? ", porta mTLS" : ""}` : r.alcanca === false ? `não alcança: ${r.erro}` : "só clássico";
    console.log(`${r.alvo}: ${como}${r.openssl ? ` · ${r.openssl}` : ""}`);
  }
}

if (import.meta.url === `file://${process.argv[1]}`) await main(process.argv.slice(2));

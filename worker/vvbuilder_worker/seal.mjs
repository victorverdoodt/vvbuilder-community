// Envelope das credenciais entre workers. Python sem dependências chama por stdin/stdout em JSON:
//   keygen                                          {publicKey, privateKey, publicKeyPq?, privateKeyPq?}
//   keygen-pq                                       {publicKeyPq, privateKeyPq} (para um par X25519 antigo ganhar o ML-KEM)
//   seal {publicKey, publicKeyPq?, plain}           v2 com a chave ML-KEM do destino, v1 sem ela
//   open {privateKey, privateKeyPq?, sealed}        abre v1 e v2
// v1: X25519 (chave efêmera) + HKDF-SHA256 + AES-256-GCM.
// v2 (criptografia pós-quântica, fase 1): X25519 e ML-KEM-768 juntos, os dois segredos no HKDF com o texto cifrado do
// ML-KEM e as duas chaves do destino no rótulo. Quem gravar o envelope hoje precisa quebrar os dois para abrir. O
// ML-KEM é do node:crypto do Node 24.7+; num Node sem ele, keygen não traz a chave PQ e o seal sai v1.
import crypto from "node:crypto";

const input = JSON.parse(await new Promise((ok) => { let s = ""; process.stdin.on("data", (d) => (s += d)); process.stdin.on("end", () => ok(s || "{}")); }));
const raw = (key, type) => key.export({ format: "der", type }).subarray(-32).toString("base64");
const pub = (b64) => crypto.createPublicKey({ key: Buffer.concat([Buffer.from("302a300506032b656e032100", "hex"), Buffer.from(b64, "base64")]), format: "der", type: "spki" });
const priv = (b64) => crypto.createPrivateKey({ key: Buffer.concat([Buffer.from("302e020100300506032b656e04220420", "hex"), Buffer.from(b64, "base64")]), format: "der", type: "pkcs8" });
const hkdf = (ikm, info) => Buffer.from(crypto.hkdfSync("sha256", ikm, Buffer.alloc(0), info, 32));
const dh = (privateKey, publicKey) => crypto.diffieHellman({ privateKey, publicKey });

// ML-KEM-768: a chave pública crua (1184 bytes, a que o navegador usa) vira SPKI pelo prefixo fixo; a privada vai em PKCS#8.
const MLKEM_SPKI = Buffer.from("308204b2300b0609608648016503040402038204a100", "hex");
const temMlKem = typeof crypto.encapsulate === "function" && (() => { try { crypto.generateKeyPairSync("ml-kem-768"); return true; } catch { return false; } })();
const pubPq = (b64) => crypto.createPublicKey({ key: Buffer.concat([MLKEM_SPKI, Buffer.from(b64, "base64")]), format: "der", type: "spki" });
const privPq = (b64) => crypto.createPrivateKey({ key: Buffer.from(b64, "base64"), format: "der", type: "pkcs8" });
const impressao = (b64) => crypto.createHash("sha256").update(Buffer.from(b64, "base64")).digest("base64");
// O texto cifrado e a chave ML-KEM entram pelo SHA-256: o info do HKDF do Node aceita até 1024 bytes.
const rotuloV2 = (epk, ct, publicKey, publicKeyPq) => Buffer.from(`vvbuilder-handoff-v2|${epk}|${impressao(ct)}|${publicKey}|${impressao(publicKeyPq)}`);

function keygenPq() {
  if (!temMlKem) return {};
  const { publicKey, privateKey } = crypto.generateKeyPairSync("ml-kem-768");
  return {
    publicKeyPq: publicKey.export({ format: "der", type: "spki" }).subarray(MLKEM_SPKI.length).toString("base64"),
    privateKeyPq: privateKey.export({ format: "der", type: "pkcs8" }).toString("base64"),
  };
}

function cifrar(key, plain) {
  const iv = crypto.randomBytes(12);
  const c = crypto.createCipheriv("aes-256-gcm", key, iv);
  const data = Buffer.concat([c.update(JSON.stringify(plain), "utf8"), c.final()]);
  return { iv: iv.toString("base64"), data: data.toString("base64"), tag: c.getAuthTag().toString("base64") };
}

const cmd = process.argv[2];
let out;
if (cmd === "keygen") {
  const { publicKey, privateKey } = crypto.generateKeyPairSync("x25519");
  out = { publicKey: raw(publicKey, "spki"), privateKey: raw(privateKey, "pkcs8"), ...keygenPq() };
} else if (cmd === "keygen-pq") {
  out = keygenPq();
} else if (cmd === "seal") {
  const eph = crypto.generateKeyPairSync("x25519");
  const epk = raw(eph.publicKey, "spki");
  const ssDh = dh(eph.privateKey, pub(input.publicKey));
  if (input.publicKeyPq) {
    if (!temMlKem) throw new Error("o destino tem chave ML-KEM e este Node não tem ML-KEM (precisa do 24.7+)");
    const { sharedKey, ciphertext } = crypto.encapsulate(pubPq(input.publicKeyPq));
    const ct = ciphertext.toString("base64");
    out = { v: 2, epk, ct, ...cifrar(hkdf(Buffer.concat([sharedKey, ssDh]), rotuloV2(epk, ct, input.publicKey, input.publicKeyPq)), input.plain) };
  } else {
    out = { v: 1, epk, ...cifrar(hkdf(ssDh, Buffer.from("vvbuilder-handoff|" + epk + "|" + input.publicKey)), input.plain) };
  }
} else if (cmd === "open") {
  const s = input.sealed;
  const p = priv(input.privateKey);
  const mine = raw(crypto.createPublicKey(p), "spki");
  const ssDh = dh(p, pub(s.epk));
  let key;
  if (s.v === 2) {
    if (!input.privateKeyPq) throw new Error("envelope v2 e o par deste worker não tem a chave ML-KEM");
    const pq = privPq(input.privateKeyPq);
    const minePq = crypto.createPublicKey(pq).export({ format: "der", type: "spki" }).subarray(MLKEM_SPKI.length).toString("base64");
    const ssKem = crypto.decapsulate(pq, Buffer.from(s.ct, "base64"));
    key = hkdf(Buffer.concat([ssKem, ssDh]), rotuloV2(s.epk, s.ct, mine, minePq));
  } else {
    key = hkdf(ssDh, Buffer.from("vvbuilder-handoff|" + s.epk + "|" + mine));
  }
  const d = crypto.createDecipheriv("aes-256-gcm", key, Buffer.from(s.iv, "base64"));
  d.setAuthTag(Buffer.from(s.tag, "base64"));
  out = JSON.parse(Buffer.concat([d.update(Buffer.from(s.data, "base64")), d.final()]).toString("utf8"));
} else {
  throw new Error("uso: seal.mjs keygen|keygen-pq|seal|open");
}
process.stdout.write(JSON.stringify(out));

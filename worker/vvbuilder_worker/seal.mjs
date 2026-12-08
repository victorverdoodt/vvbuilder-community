// Envelope das credenciais entre workers: X25519 (chave efêmera) + HKDF-SHA256 + AES-256-GCM.
// Python sem dependências chama por stdin/stdout em JSON: keygen | seal {publicKey, plain} | open {privateKey, sealed}.
import crypto from "node:crypto";

const input = JSON.parse(await new Promise((ok) => { let s = ""; process.stdin.on("data", (d) => (s += d)); process.stdin.on("end", () => ok(s || "{}")); }));
const raw = (key, type) => key.export({ format: "der", type }).subarray(-32).toString("base64");
const pub = (b64) => crypto.createPublicKey({ key: Buffer.concat([Buffer.from("302a300506032b656e032100", "hex"), Buffer.from(b64, "base64")]), format: "der", type: "spki" });
const priv = (b64) => crypto.createPrivateKey({ key: Buffer.concat([Buffer.from("302e020100300506032b656e04220420", "hex"), Buffer.from(b64, "base64")]), format: "der", type: "pkcs8" });
const derive = (privateKey, publicKey, info) => Buffer.from(crypto.hkdfSync("sha256", crypto.diffieHellman({ privateKey, publicKey }), Buffer.alloc(0), info, 32));

const cmd = process.argv[2];
let out;
if (cmd === "keygen") {
  const { publicKey, privateKey } = crypto.generateKeyPairSync("x25519");
  out = { publicKey: raw(publicKey, "spki"), privateKey: raw(privateKey, "pkcs8") };
} else if (cmd === "seal") {
  const eph = crypto.generateKeyPairSync("x25519");
  const epk = raw(eph.publicKey, "spki");
  const key = derive(eph.privateKey, pub(input.publicKey), Buffer.from("vvbuilder-handoff|" + epk + "|" + input.publicKey));
  const iv = crypto.randomBytes(12);
  const c = crypto.createCipheriv("aes-256-gcm", key, iv);
  const data = Buffer.concat([c.update(JSON.stringify(input.plain), "utf8"), c.final()]);
  out = { v: 1, epk, iv: iv.toString("base64"), data: data.toString("base64"), tag: c.getAuthTag().toString("base64") };
} else if (cmd === "open") {
  const s = input.sealed;
  const p = priv(input.privateKey);
  const mine = raw(crypto.createPublicKey(p), "spki");
  const key = derive(p, pub(s.epk), Buffer.from("vvbuilder-handoff|" + s.epk + "|" + mine));
  const d = crypto.createDecipheriv("aes-256-gcm", key, Buffer.from(s.iv, "base64"));
  d.setAuthTag(Buffer.from(s.tag, "base64"));
  out = JSON.parse(Buffer.concat([d.update(Buffer.from(s.data, "base64")), d.final()]).toString("utf8"));
} else {
  throw new Error("uso: seal.mjs keygen|seal|open");
}
process.stdout.write(JSON.stringify(out));

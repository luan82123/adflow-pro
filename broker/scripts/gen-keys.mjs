import { webcrypto } from "node:crypto";
import { chmod, mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

const subtle = webcrypto.subtle;
const hmac = webcrypto.getRandomValues(new Uint8Array(32));
const signing = await subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]);
const pkcs8 = new Uint8Array(await subtle.exportKey("pkcs8", signing.privateKey));
const spki = new Uint8Array(await subtle.exportKey("spki", signing.publicKey));

function b64(bytes) {
  return Buffer.from(bytes).toString("base64");
}

function pem(bytes, label) {
  const lines = b64(bytes).match(/.{1,64}/g).join("\n");
  return `-----BEGIN ${label}-----\n${lines}\n-----END ${label}-----\n`;
}

const dir = await mkdtemp(join(tmpdir(), "adflow-broker-"));
const file = join(dir, "keys.txt");
const body = [
  "# Local only. Do not commit this file or paste it into chat.",
  `STATE_HMAC_KEY=${b64(hmac)}`,
  `BROKER_SIGNING_KEY=${b64(pkcs8)}`,
  `BROKER_PUBLIC_KEY_PEM=${JSON.stringify(pem(spki, "PUBLIC KEY"))}`,
  "",
].join("\n");
await writeFile(file, body, { mode: 0o600 });
await chmod(file, 0o600);
process.stdout.write(`${file}\n`);

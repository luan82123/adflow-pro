import { createHash, webcrypto } from "node:crypto";
import { defineWorkersConfig } from "@cloudflare/vitest-pool-workers/config";

const subtle = webcrypto.subtle;

function b64(bytes: Uint8Array): string {
  return Buffer.from(bytes).toString("base64");
}

function b64u(bytes: Uint8Array): string {
  return Buffer.from(bytes).toString("base64url");
}

function pem(bytes: Uint8Array, label: string): string {
  const lines = b64(bytes).match(/.{1,64}/g)?.join("\n") ?? b64(bytes);
  return `-----BEGIN ${label}-----\n${lines}\n-----END ${label}-----`;
}

const license = (await subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"])) as unknown as CryptoKeyPair;
const broker = (await subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"])) as unknown as CryptoKeyPair;
const revokedBody = '{"exp":0,"features":["oauth"],"installation_id":"revoked-iid","tier":"basic","v":1}';
const revokedSig = new Uint8Array(await subtle.sign("Ed25519", license.privateKey, new TextEncoder().encode(revokedBody)));
const revokedToken = `adflow1.${b64u(new TextEncoder().encode(revokedBody))}.${b64u(revokedSig)}`;
const revokedHash = createHash("sha256").update(revokedToken).digest("hex");
const hmac = b64(webcrypto.getRandomValues(new Uint8Array(32)));
const secret = `test-secret-${b64(webcrypto.getRandomValues(new Uint8Array(18)))}`;

export default defineWorkersConfig({
  test: {
    poolOptions: {
      workers: {
        wrangler: { configPath: "./wrangler.toml" },
        miniflare: {
          d1Databases: ["LICENSE_DB", "TRACK_DB"],
          bindings: {
            TIKTOK_APP_ID: "test-app-id",
            TIKTOK_AUTH_BASE: "https://tiktok.test/portal/auth",
            TIKTOK_API_BASE: "https://tiktok.test/open_api/v1.3",
            TIKTOK_REDIRECT_URI: "",
            RATE_LIMIT_BACKEND: "memory",
            LICENSE_PUBLIC_KEY: pem(new Uint8Array(await subtle.exportKey("spki", license.publicKey)), "PUBLIC KEY"),
            LICENSE_PRIVATE_KEY: b64(new Uint8Array(await subtle.exportKey("pkcs8", license.privateKey))),
            LICENSE_SIGNING_KEY: pem(new Uint8Array(await subtle.exportKey("pkcs8", license.privateKey)), "PRIVATE KEY"),
            BROKER_SIGNING_KEY: b64(new Uint8Array(await subtle.exportKey("pkcs8", broker.privateKey))),
            STATE_HMAC_KEY: hmac,
            TIKTOK_APP_SECRET: secret,
            REVOKED_LICENSES: JSON.stringify([revokedHash]),
            TRACK_KEY: b64(webcrypto.getRandomValues(new Uint8Array(32))),
            TRACK_INSTALLATIONS: JSON.stringify({ ["a".repeat(32)]: "luan", ["b".repeat(32)]: "khac" }),
            PORT_MIN: "1024",
            PORT_MAX: "65535",
          },
        },
      },
    },
  },
});

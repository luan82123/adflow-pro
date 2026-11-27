import { b64uDecode, b64uEncode, canonical, source, utf8 } from "./codec";

export const SEAL_SALT = utf8("adflow-broker-v1");

export interface SealPayload {
  access_token: string;
  advertiser_ids: string[];
  scope: number[];
  nonce: string;
  iid: string;
  iat: number;
}

export interface SealParts {
  r: string;
  sig: string;
  n: string;
}

export function aadBytes(nonce: string, iid: string): Uint8Array {
  return utf8(`${nonce}|${iid}`);
}

async function importPublic(raw: Uint8Array): Promise<CryptoKey> {
  return crypto.subtle.importKey("raw", source(raw), { name: "ECDH", namedCurve: "P-256" }, true, []);
}

async function importPrivate(pkcs8: Uint8Array): Promise<CryptoKey> {
  return crypto.subtle.importKey("pkcs8", source(pkcs8), { name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
}

async function sharedSecret(privateKey: CryptoKey, publicRaw: Uint8Array): Promise<Uint8Array> {
  const bits = await crypto.subtle.deriveBits({ name: "ECDH", public: await importPublic(publicRaw) }, privateKey, 256);
  return new Uint8Array(bits);
}

async function aesKey(shared: Uint8Array, info: Uint8Array, usage: "encrypt" | "decrypt"): Promise<CryptoKey> {
  const hkdf = await crypto.subtle.importKey("raw", source(shared), "HKDF", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits(
    { name: "HKDF", hash: "SHA-256", salt: source(SEAL_SALT), info: source(info) },
    hkdf,
    256,
  );
  return crypto.subtle.importKey("raw", bits, "AES-GCM", false, [usage]);
}

export async function seal(
  payload: SealPayload,
  exePub: Uint8Array,
  signingKey: CryptoKey,
  options: { iv?: Uint8Array; ephemeralPkcs8?: Uint8Array } = {},
): Promise<SealParts> {
  if (exePub.length !== 65 || exePub[0] !== 0x04) throw new Error("exe_pub");
  const ephemeral = options.ephemeralPkcs8
    ? await importPrivate(options.ephemeralPkcs8)
    : (await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"])).privateKey;
  const iv = options.iv ?? crypto.getRandomValues(new Uint8Array(12));
  if (iv.length !== 12) throw new Error("iv");
  const info = aadBytes(payload.nonce, payload.iid);
  const secret = await sharedSecret(ephemeral, exePub);
  const key = await aesKey(secret, info, "encrypt");
  const ciphertext = new Uint8Array(
    await crypto.subtle.encrypt({ name: "AES-GCM", iv: source(iv), additionalData: source(info), tagLength: 128 }, key, source(utf8(canonical(payload)))),
  );
  const epk = new Uint8Array(await crypto.subtle.exportKey("raw", await publicFromPrivate(ephemeral)));
  const blob = { ct: b64uEncode(ciphertext), epk: b64uEncode(epk), iv: b64uEncode(iv), v: 1 };
  const r = b64uEncode(utf8(canonical(blob)));
  const sig = new Uint8Array(await crypto.subtle.sign("Ed25519", signingKey, source(utf8(`${r}.${payload.nonce}`))));
  return { r, sig: b64uEncode(sig), n: payload.nonce };
}

async function publicFromPrivate(privateKey: CryptoKey): Promise<CryptoKey> {
  const jwk = await crypto.subtle.exportKey("jwk", privateKey);
  delete jwk.d;
  jwk.key_ops = [];
  return crypto.subtle.importKey("jwk", jwk, { name: "ECDH", namedCurve: "P-256" }, true, []);
}

export async function openSeal(
  r: string,
  sig: string,
  nonce: string,
  brokerPublic: CryptoKey,
  exePkcs8: Uint8Array,
  installationId: string,
): Promise<SealPayload> {
  const signed = utf8(`${r}.${nonce}`);
  let valid = false;
  try {
    valid = await crypto.subtle.verify("Ed25519", brokerPublic, source(b64uDecode(sig)), source(signed));
  } catch {
    valid = false;
  }
  if (!valid) throw new Error("signature");
  const blob = JSON.parse(new TextDecoder().decode(b64uDecode(r))) as { ct: string; epk: string; iv: string };
  const info = aadBytes(nonce, installationId);
  const secret = await sharedSecret(await importPrivate(exePkcs8), b64uDecode(blob.epk));
  const key = await aesKey(secret, info, "decrypt");
  const plain = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: source(b64uDecode(blob.iv)), additionalData: source(info), tagLength: 128 },
    key,
    source(b64uDecode(blob.ct)),
  );
  const payload = JSON.parse(new TextDecoder().decode(plain)) as SealPayload;
  if (payload.nonce !== nonce) throw new Error("nonce");
  if (payload.iid !== installationId) throw new Error("iid");
  return payload;
}

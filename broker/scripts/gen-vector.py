"""Sinh vector seal cố định cho pytest và vitest. Khoá là seed thử, không phải secret thật."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from broker_client import seal  # noqa: E402
from license import b64u_encode, canonical_payload  # noqa: E402

ED_SEED = bytes.fromhex("11" * 32)
EPH_SEED = bytes.fromhex("22" * 32)
EXE_SEED = bytes.fromhex("33" * 32)
IV = bytes.fromhex("41" * 12)
NONCE_RAW = bytes.fromhex("44" * 16)


def p256(seed: bytes):
    return ec.derive_private_key(int.from_bytes(seed, "big"), ec.SECP256R1())


def pkcs8(key) -> str:
    der = key.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption())
    import base64

    return base64.b64encode(der).decode("ascii")


def main() -> None:
    signing = Ed25519PrivateKey.from_private_bytes(ED_SEED)
    public = signing.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    ephemeral = p256(EPH_SEED)
    exe = p256(EXE_SEED)
    exe_pub = exe.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    nonce = b64u_encode(NONCE_RAW)
    payload = {
        "access_token": "vector-access-token",
        "advertiser_ids": ["7123456789"],
        "iat": 1700000000,
        "iid": "iid-vector-0001",
        "nonce": nonce,
        "scope": [1, 4],
    }
    token_r, signature, nonce_out = seal(payload, exe_pub, signing, iv=IV, ephemeral=ephemeral)
    if nonce_out != nonce:
        raise SystemExit("nonce")
    out = {
        "note": "Test vector only. Seeds are public. Not a production key.",
        "plaintext": canonical_payload(payload).decode("utf-8"),
        "payload": payload,
        "nonce_raw_hex": NONCE_RAW.hex(),
        "iv_b64u": b64u_encode(IV),
        "exe_pub_b64u": b64u_encode(exe_pub),
        "exe_pkcs8_b64": pkcs8(exe),
        "eph_pkcs8_b64": pkcs8(ephemeral),
        "broker_pkcs8_b64": pkcs8(signing),
        "broker_public_pem": public,
        "r": token_r,
        "sig": signature,
        "n": nonce,
    }
    dest = Path(__file__).resolve().parents[1] / "test" / "vectors" / "seal-v1.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    sys.stdout.write(str(dest) + "\n")


if __name__ == "__main__":
    main()

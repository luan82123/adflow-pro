"""CLI cho người bán: tạo cặp khoá Ed25519 và phát hành giấy phép AdFlow.

Không đóng gói file này cùng khoá riêng vào bản exe giao cho khách.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
)

from license import (
    TIER_ACCOUNT_CAP,
    check_license,
    features_for_tier,
    issue_token,
    load_public_key,
)


def cmd_keygen(args: argparse.Namespace) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    (out / "private.pem").write_bytes(
        key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    )
    (out / "public.pem").write_bytes(key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    try:
        (out / "private.pem").chmod(0o600)
    except OSError:
        pass
    print(f"Đã ghi {out / 'private.pem'} và {out / 'public.pem'}")
    print("Chỉ đưa public.pem vào bản cài đặt của khách. Giữ private.pem ở máy người bán.")
    return 0


def cmd_issue(args: argparse.Namespace) -> int:
    private = load_pem_private_key(Path(args.private).read_bytes(), password=None)
    from license import embedded_public_key

    if private.public_key().public_bytes_raw() == embedded_public_key().public_bytes_raw():
        if not (args.installation_id or "").strip():
            print(
                "Khoá sản xuất bắt buộc --installation-id. Giấy phép bán phải gắn với máy khách.",
                file=sys.stderr,
            )
            return 2
    features = features_for_tier(args.tier)
    extra = [part.strip() for part in (args.features or "").split(",") if part.strip()]
    features = list(dict.fromkeys([*features, *extra]))
    cap = TIER_ACCOUNT_CAP[args.tier] if args.max_accounts is None else args.max_accounts
    payload = {
        "v": 1,
        "customer": args.customer,
        "tier": args.tier,
        "features": features,
        "max_ad_accounts": int(cap),
        "exp": int(time.time()) + int(args.days) * 86400,
        "installation_id": args.installation_id or "",
        "note": args.note or "",
    }
    token = issue_token(private, payload)
    if args.out:
        Path(args.out).write_text(token + "\n", encoding="utf-8")
        print(f"Đã ghi {args.out}")
    else:
        print(token)
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    token = Path(args.license).read_text(encoding="utf-8").strip() if args.license else sys.stdin.read().strip()
    pub = load_public_key(Path(args.public))
    result = check_license(token, pub, installation_id=args.installation_id or "")
    print(
        json.dumps(
            {
                "valid": result.valid,
                "reason": result.reason,
                "tier": result.tier,
                "customer": result.customer,
                "features": sorted(result.features),
                "max_ad_accounts": result.max_ad_accounts,
                "exp": result.exp,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if result.valid else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phát hành giấy phép AdFlow Pro")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_key = sub.add_parser("keygen")
    p_key.add_argument("--out", required=True)
    p_key.set_defaults(func=cmd_keygen)
    p_issue = sub.add_parser("issue")
    p_issue.add_argument("--private", required=True)
    p_issue.add_argument("--tier", required=True, choices=sorted(TIER_ACCOUNT_CAP))
    p_issue.add_argument("--customer", required=True)
    p_issue.add_argument("--days", type=int, default=365)
    p_issue.add_argument("--max-accounts", type=int, default=None)
    p_issue.add_argument("--features", default="", help="Khoá bổ sung, cộng vào tầng. Không thay thế tầng.")
    p_issue.add_argument("--installation-id", default="")
    p_issue.add_argument("--note", default="")
    p_issue.add_argument("--out", default="")
    p_issue.set_defaults(func=cmd_issue)
    p_ins = sub.add_parser("inspect")
    p_ins.add_argument("--public", required=True)
    p_ins.add_argument("--license", default="")
    p_ins.add_argument("--installation-id", default="")
    p_ins.set_defaults(func=cmd_inspect)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

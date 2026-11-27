"""Một hàm xoá token khỏi mọi chuỗi đưa ra flash, log, audit hoặc lỗi."""

from __future__ import annotations

import re
from urllib.parse import quote

_provider = None


def bind_secret_provider(provider) -> None:
    """provider() trả token hiện tại và app secret. Gọi lúc ghi, không lúc bind."""
    global _provider
    _provider = provider


def current_secrets() -> tuple[str, ...]:
    if _provider is None:
        return ()
    try:
        values = _provider() or ()
    except Exception:
        return ()
    found: list[str] = []
    for value in values:
        text = str(value or "")
        if len(text) >= 6 and text not in found:
            found.append(text)
    return tuple(found)


def redact(text: str, *secrets: str) -> str:
    """Xoá URL, access_token (mọi kiểu chữ và %3D/%3d) và các secret được truyền vào."""
    cleaned = str(text or "")
    cleaned = re.sub(r"https?://\S+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(?i)access[_-]?token(?:\s*(?:=|%3d|:)\s*\S+)?", "***", cleaned)
    cleaned = re.sub(r"(?i)(token|secret|password)\s*=\s*\S+", r"\1=***", cleaned)
    merged: list[str] = []
    for value in (*secrets, *current_secrets()):
        item = str(value or "")
        if len(item) >= 6 and item not in merged:
            merged.append(item)
    for secret in sorted(merged, key=len, reverse=True):
        cleaned = cleaned.replace(secret, "***")
        encoded = quote(secret, safe="")
        if encoded and encoded != secret:
            cleaned = cleaned.replace(encoded, "***")
    return " ".join(cleaned.split())

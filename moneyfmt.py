"""Hiển thị tiền. Không dùng ký hiệu khoa học."""

from __future__ import annotations

import math


def money(value, currency: str = "VND") -> str:
    """VND không có số lẻ, dấu chấm ngăn nghìn. USD, EUR, GBP có 2 số lẻ."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(number):
        return ""
    cur = str(currency or "?").upper()
    if cur == "VND":
        text = f"{number:,.0f}".replace(",", ".")
    else:
        text = f"{number:,.2f}"
    return f"{text} {cur}"

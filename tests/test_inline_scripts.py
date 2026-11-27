"""Hồi quy: JS viết bên trong <script src=...>…</script> bị trình duyệt bỏ qua (QL-28/QL-30 từng hỏng vì vậy)."""

import re
from pathlib import Path

import pytest

TEMPLATES = sorted((Path(__file__).resolve().parents[1] / "templates").glob("*.html"))


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_no_code_inside_external_script_tags(path):
    text = path.read_text(encoding="utf-8")
    for match in re.finditer(r"<script\b[^>]*\bsrc=[^>]*>(.*?)</script>", text, re.S | re.I):
        assert not match.group(1).strip(), f"{path.name}: có code trong thẻ <script src> — sẽ không chạy"


def test_new_ui_scripts_are_in_runnable_blocks(client):
    page = client.get("/campaigns/new").get_data(as_text=True)
    for marker in ("px-trigger", "carousel-block", "budget-input-mode"):
        blocks = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", page, re.S)
        assert any(marker in block for block in blocks), marker

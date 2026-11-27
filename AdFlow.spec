# -*- mode: python ; coding: utf-8 -*-
# Đóng gói trên Windows: pyinstaller AdFlow.spec
# Không nhúng App Secret, không nhúng khoá riêng của người bán.

a = Analysis(
    ["app.py"],
    pathex=[],
    binaries=[],
    datas=[
        ("templates", "templates"),
        ("static", "static"),
        ("keys/prod_public.pem", "keys"),
        ("keys/broker_public.pem", "keys"),
        ("keys/dev_public.pem", "keys"),
        ("docs/HUONG-DAN-SU-DUNG.md", "docs"),
        ("docs/HUONG-DAN-SU-DUNG.html", "docs"),
        ("keys/demo-ai.adflow", "keys"),
        ("keys/demo-basic.adflow", "keys"),
        ("data/targeting_static.json", "data"),
    ],
    hiddenimports=["cryptography", "cryptography.hazmat.primitives.asymmetric.ed25519"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["license_tool", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="AdFlowPro",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
)

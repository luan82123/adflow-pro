# -*- mode: python ; coding: utf-8 -*-
# Bản bán. Không nhúng giấy phép demo, khoá dev, khoá riêng, hay license_tool.
# Khoá dev không đi cùng bản bán. Giấy phép khách ký bằng khoá sản xuất. Broker ký bằng keys/broker_public.pem.

a = Analysis(
    ["app.py"],
    pathex=[],
    binaries=[],
    datas=[
        ("templates", "templates"),
        ("static", "static"),
        ("keys/prod_public.pem", "keys"),
        ("keys/broker_public.pem", "keys"),
        ("docs/HUONG-DAN-SU-DUNG.md", "docs"),
        ("docs/HUONG-DAN-SU-DUNG.html", "docs"),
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
    upx=False,
    console=True,
)

#!/bin/bash
# Build AdFlow Pro cho macOS: dist/AdFlowPro-<sha>-mac-<arm64|x86_64>.dmg
# Chạy trên máy Mac (hoặc GitHub Actions macOS). Cần Python 3.11+ (python.org hoặc Homebrew).
set -euo pipefail
cd "$(dirname "$0")/../.."
SHORTSHA="${1:-dev}"
PY="${PYTHON:-python3}"
ARCH="$(uname -m)"

"$PY" -c 'import sys; assert sys.version_info[:2] >= (3, 11), "Cần Python 3.11 trở lên"'
[ -x .venv-mac/bin/python ] || "$PY" -m venv .venv-mac
.venv-mac/bin/python -m pip install -q -U pip
.venv-mac/bin/python -m pip install -q -r requirements.txt pyinstaller "pywebview==6.2.1"
BASEVER="$(sed -n 's/^APP_VERSION = "\([0-9.]*\).*/\1/p' version.py)"
echo "APP_VERSION = \"${BASEVER}+${SHORTSHA}\"" > version.py
echo "Phiên bản: ${BASEVER}+${SHORTSHA}"

# Dọn bản build cũ của chính thư mục này (build/mac, dist/...).
for old in build/mac dist/AdFlowPro "dist/AdFlow Pro.app"; do
  if [ -e "$old" ]; then /bin/rm -r "$old"; fi
done
.venv-mac/bin/python -m PyInstaller --noconfirm --workpath build/mac AdFlow.mac.spec
APP="dist/AdFlow Pro.app"
codesign --force --deep --sign - "$APP"   # ký ad-hoc: chip Apple bắt buộc có chữ ký mới chạy
codesign --verify --deep --strict --verbose=2 "$APP"

# Kiểm tra gói: nạp app + WebKit rồi thoát, đọc nhật ký.
SMOKE="$(mktemp -d)"
ADFLOW_SMOKE_TEST=1 ADFLOW_DATA="$SMOKE" "$APP/Contents/MacOS/AdFlowPro" || true
if ! grep -q "SMOKE OK" "$SMOKE/logs/adflow.log"; then
  echo "SMOKE TEST THẤT BẠI"; cat "$SMOKE/logs/adflow.log" || true; exit 1
fi
echo "Smoke test OK"

STAGE="$(mktemp -d)"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
cp scripts/mac/DOC-TRUOC-MAC.txt "$STAGE/Đọc trước khi cài.txt"
DMG="dist/AdFlowPro-${SHORTSHA}-mac-${ARCH}.dmg"
hdiutil create -volname "AdFlow Pro" -srcfolder "$STAGE" -ov -format ULMO "$DMG" >/dev/null
shasum -a 256 "$DMG" | tee "$DMG.sha256.txt"
echo "XONG: $DMG"

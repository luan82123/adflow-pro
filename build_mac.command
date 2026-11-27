#!/bin/bash
# Double-click trên Mac để build AdFlow Pro (.dmg). Lần đầu: chuột phải > Open.
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "Máy chưa có Python 3. Cài tại https://www.python.org/downloads/macos/ rồi chạy lại."
  read -r -p "Bấm Enter để đóng..." _; exit 1
fi
SHA="$(cat SHORTSHA.txt 2>/dev/null || echo dev)"
bash scripts/mac/build_mac.sh "$SHA" && open dist
read -r -p "Bấm Enter để đóng..." _

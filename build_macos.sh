#!/usr/bin/env bash
# Build the Apple Silicon macOS app: dist/链接解析下载器.app (+ .zip/.dmg).
set -euo pipefail
cd "$(dirname "$0")"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "build_macos.sh must run on macOS." >&2
  exit 1
fi
ARCH="$(uname -m)"
if [[ "$ARCH" != "arm64" ]]; then
  echo "This build targets Apple Silicon (arm64); current arch: $ARCH" >&2
  exit 1
fi

PYTHON_BIN="${PYTHON_BIN:-python3}"
command -v "$PYTHON_BIN" >/dev/null || { echo "Python 3 not found" >&2; exit 1; }
command -v go >/dev/null || { echo "Go not found (install Go, then rerun)" >&2; exit 1; }

VENV=".venv-macos"
if [[ ! -x "$VENV/bin/python" ]]; then
  "$PYTHON_BIN" -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install --upgrade pip
"$VENV/bin/python" -m pip install -r requirements-macos.txt

# Go pan/download engine (same build tags as CI / Android).
mkdir -p pan/bin
(
  cd pan
  CGO_ENABLED=0 GOOS=darwin GOARCH=arm64 go build \
    -tags nowebtorrent,purego_utp -trimpath -ldflags='-s -w' \
    -o bin/pan-engine ./cmd/pan-engine
)
chmod +x pan/bin/pan-engine

# Static arm64 ffmpeg/ffprobe (links only system frameworks), unless supplied.
mkdir -p ffmpeg build
for tool in ffmpeg ffprobe; do
  if [[ ! -x "ffmpeg/$tool" ]]; then
    echo "Downloading static $tool for macOS arm64..."
    curl -fL --retry 3 \
      "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/${tool}.zip" \
      -o "build/${tool}.zip"
    unzip -o -q "build/${tool}.zip" -d ffmpeg
    rm -rf ffmpeg/__MACOSX
  fi
  chmod +x "ffmpeg/$tool"
  codesign --force --sign - "ffmpeg/$tool" >/dev/null 2>&1 || true
done
codesign --force --sign - pan/bin/pan-engine >/dev/null 2>&1 || true

# App icon (.icns) from the bundled 1024px PNG.
if [[ -f app/icon.png ]] && command -v sips >/dev/null && command -v iconutil >/dev/null; then
  ICONSET="build/AppIcon.iconset"
  rm -rf "$ICONSET"
  mkdir -p "$ICONSET"
  for size in 16 32 64 128 256 512; do
    sips -z "$size" "$size" app/icon.png --out "$ICONSET/icon_${size}x${size}.png" >/dev/null
    double=$((size * 2))
    sips -z "$double" "$double" app/icon.png --out "$ICONSET/icon_${size}x${size}@2x.png" >/dev/null
  done
  iconutil -c icns "$ICONSET" -o build/AppIcon.icns
fi

rm -rf dist/链接解析下载器.app dist/链接解析下载器
"$VENV/bin/python" -m PyInstaller build_macos.spec --noconfirm

APP="dist/链接解析下载器.app"
test -d "$APP"
# Ad-hoc signature so Apple Silicon will launch the locally built bundle.
# This is not Developer ID signing/notarization; see README_MACOS.md.
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"

VERSION="$("$VENV/bin/python" -c 'from app import APP_VERSION; print(APP_VERSION)')"
ZIP="dist/LinkDownloader-${VERSION}-macos-arm64.zip"
DMG="dist/LinkDownloader-${VERSION}-macos-arm64.dmg"
rm -f "$ZIP" "$DMG"
ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZIP"
hdiutil create -volname "链接解析下载器" -srcfolder "$APP" -ov -format UDZO "$DMG" >/dev/null
shasum -a 256 "$ZIP" "$DMG" > dist/SHA256SUMS-macos.txt

echo "Built:"
echo "  $APP"
echo "  $ZIP"
echo "  $DMG"

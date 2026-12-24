#!/usr/bin/env bash
# Builds BloodNote in release mode (-O3) and packages a native macOS .app bundle
# with a multi-resolution AppIcon.icns generated from assets/icon.svg.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_DIR="${1:-/Applications/BloodNote.app}"
BIN_LINK="${HOME}/.local/bin/bloodnote"
VERSION="0.1.0"

export PATH="${HOME}/.blood/bin:${PATH}"

cd "$ROOT_DIR"

echo "==> Building BloodNote (release -O3)..."
blood build --release

TMP_DIR="$(mktemp -d -t bloodnote_pkg)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "==> Generating macOS AppIcon.icns from assets/icon.svg..."
mkdir -p "$TMP_DIR/AppIcon.iconset"
qlmanage -t -s 1024 -o "$TMP_DIR" assets/icon.svg >/dev/null 2>&1
SRC_PNG="$TMP_DIR/icon.svg.png"

sips -z 16 16     "$SRC_PNG" --out "$TMP_DIR/AppIcon.iconset/icon_16x16.png" >/dev/null
sips -z 32 32     "$SRC_PNG" --out "$TMP_DIR/AppIcon.iconset/icon_16x16@2x.png" >/dev/null
sips -z 32 32     "$SRC_PNG" --out "$TMP_DIR/AppIcon.iconset/icon_32x32.png" >/dev/null
sips -z 64 64     "$SRC_PNG" --out "$TMP_DIR/AppIcon.iconset/icon_32x32@2x.png" >/dev/null
sips -z 128 128   "$SRC_PNG" --out "$TMP_DIR/AppIcon.iconset/icon_128x128.png" >/dev/null
sips -z 256 256   "$SRC_PNG" --out "$TMP_DIR/AppIcon.iconset/icon_128x128@2x.png" >/dev/null
sips -z 256 256   "$SRC_PNG" --out "$TMP_DIR/AppIcon.iconset/icon_256x256.png" >/dev/null
sips -z 512 512   "$SRC_PNG" --out "$TMP_DIR/AppIcon.iconset/icon_256x256@2x.png" >/dev/null
sips -z 512 512   "$SRC_PNG" --out "$TMP_DIR/AppIcon.iconset/icon_512x512.png" >/dev/null
sips -z 1024 1024 "$SRC_PNG" --out "$TMP_DIR/AppIcon.iconset/icon_512x512@2x.png" >/dev/null

iconutil -c icns "$TMP_DIR/AppIcon.iconset" -o "$TMP_DIR/AppIcon.icns"

echo "==> Packaging ${APP_DIR}..."
rm -rf "$APP_DIR"
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"
cp bloodnote "$APP_DIR/Contents/MacOS/bloodnote"
chmod 755 "$APP_DIR/Contents/MacOS/bloodnote"
cp "$TMP_DIR/AppIcon.icns" "$APP_DIR/Contents/Resources/AppIcon.icns"
cp assets/icon.svg "$APP_DIR/Contents/Resources/icon.svg"

cat > "$APP_DIR/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>en</string>
  <key>CFBundleDisplayName</key>
  <string>BloodNote</string>
  <key>CFBundleExecutable</key>
  <string>bloodnote</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundleIdentifier</key>
  <string>com.bloodnote.desktop</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>BloodNote</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>${VERSION}</string>
  <key>CFBundleVersion</key>
  <string>${VERSION}</string>
  <key>LSApplicationCategoryType</key>
  <string>public.app-category.productivity</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSSupportsAutomaticGraphicsSwitching</key>
  <true/>
  <key>NSPrincipalClass</key>
  <string>NSApplication</string>
  <key>CFBundleDocumentTypes</key>
  <array>
    <dict>
      <key>CFBundleTypeName</key>
      <string>Markdown Document</string>
      <key>CFBundleTypeRole</key>
      <string>Editor</string>
      <key>LSItemContentTypes</key>
      <array>
        <string>net.daringfireball.markdown</string>
      </array>
    </dict>
  </array>
</dict>
</plist>
PLIST

codesign --force --deep --sign - "$APP_DIR"

mkdir -p "$(dirname "$BIN_LINK")"
ln -sf "$APP_DIR/Contents/MacOS/bloodnote" "$BIN_LINK"

echo "==> Installed: ${APP_DIR}"
echo "==> CLI link:  ${BIN_LINK}"
"$BIN_LINK" --version

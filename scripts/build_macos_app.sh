#!/usr/bin/env bash
# Build CryptoGuard.app — a thin native window around the local console.
#
# Design notes:
# * The bundle carries no product logic. It records the interpreter and project
#   path at build time and starts `python3 -m cryptoguard serve` on a free port.
#   A desktop build therefore cannot drift from the browser build.
# * The interpreter is embedded rather than assumed: /usr/bin/python3 on macOS is
#   still 3.9, and this project needs >= 3.11. If the recorded interpreter is
#   missing at launch, the app says so instead of failing to open.
# * Ad-hoc signing keeps Gatekeeper quiet for a locally built app. It is not a
#   substitute for Developer ID signing before distribution.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_NAME="CryptoGuard"
DIST="$ROOT/dist"
APP="$DIST/$APP_NAME.app"
PYTHON_BIN="${CRYPTOGUARD_PYTHON:-$(command -v python3)}"
VERSION="0.3.0"

echo "==> 项目根目录: $ROOT"
echo "==> 解释器: $PYTHON_BIN"
"$PYTHON_BIN" - <<'PY'
import sys
if sys.version_info < (3, 11):
    raise SystemExit(f"需要 Python >= 3.11，当前 {sys.version.split()[0]}")
print("==> Python 版本检查通过")
PY

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

echo "==> 编译 Swift 外壳"
swiftc -O \
  -target arm64-apple-macosx13.0 \
  -framework Cocoa -framework WebKit \
  -o "$APP/Contents/MacOS/$APP_NAME" \
  "$ROOT/macapp/CryptoGuardApp.swift"

echo "==> 写入 Info.plist"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$APP_NAME</string>
  <key>CFBundleDisplayName</key><string>CryptoGuard 本地研究台</string>
  <key>CFBundleIdentifier</key><string>com.cryptoguard.console</string>
  <key>CFBundleExecutable</key><string>$APP_NAME</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSPrincipalClass</key><string>NSApplication</string>
  <key>NSAppTransportSecurity</key>
  <dict>
    <key>NSAllowsLocalNetworking</key><true/>
  </dict>
</dict>
</plist>
PLIST

echo "==> 写入运行配置"
"$PYTHON_BIN" - "$APP/Contents/Resources/app-config.json" "$PYTHON_BIN" "$ROOT" <<'PY'
import json, sys
target, python_bin, root = sys.argv[1:4]
with open(target, "w", encoding="utf-8") as fh:
    json.dump({"python": python_bin, "projectRoot": root}, fh, ensure_ascii=False, indent=2)
print(f"    python     = {python_bin}")
print(f"    projectRoot= {root}")
PY

echo "==> 签名（ad-hoc）"
codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || echo "    [警告] 签名失败，首次打开可能需要在系统设置中允许"

echo
echo "构建完成: $APP"
echo "双击打开，或执行: open \"$APP\""
echo "日志目录: ~/Library/Logs/CryptoGuard/server.log"

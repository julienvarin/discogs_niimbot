#!/bin/bash
# Build "Discogs Labels.app": a Dock icon that starts the label printer in
# the background (print_labels_api.py --app) and opens the collection page.
#
#   ./macos/build_app.sh                      # → ~/Applications/Discogs Labels.app
#   ./macos/build_app.sh "/Applications/Discogs Labels.app"
#
# Then drag the app from Finder to the Dock. Re-run after moving the repo.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
APP="${1:-$HOME/Applications/Discogs Labels.app}"
NAME="Discogs Labels"

if [[ "$(uname)" != "Darwin" ]]; then
  echo "This builds a macOS app; run it on your Mac." >&2
  exit 1
fi

echo "Building $APP"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

# --- icon: macos/icon.png → AppIcon.icns ---
ICON_PNG="$REPO/macos/icon.png"
[[ -f "$ICON_PNG" ]] || python3 "$REPO/macos/make_icon.py"
TMP="$(mktemp -d)"
ICONSET="$TMP/AppIcon.iconset"
mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$ICON_PNG" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s * 2)) $((s * 2)) "$ICON_PNG" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"
rm -rf "$TMP"

# --- Info.plist ---
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$NAME</string>
  <key>CFBundleDisplayName</key><string>$NAME</string>
  <key>CFBundleIdentifier</key><string>local.discogs-niimbot.labels</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>launcher</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSBluetoothAlwaysUsageDescription</key>
  <string>Discogs Labels prints record labels on your Niimbot printer over Bluetooth.</string>
</dict>
</plist>
PLIST

# --- launcher (the bundle's executable) ---
sed "s|__REPO__|$REPO|g" "$REPO/macos/launcher.sh" > "$APP/Contents/MacOS/launcher"
chmod +x "$APP/Contents/MacOS/launcher"

touch "$APP"  # nudge Finder/Dock to pick up the icon
echo "Done. Open it once from Finder, then drag it to the Dock (or right-click its Dock icon → Options → Keep in Dock)."

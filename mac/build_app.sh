#!/bin/bash
# Construit « Groove Cut.app » (dossier dist/) à partir du repo. Aucun outil Apple nécessaire.
set -e
cd "$(dirname "$0")/.."
BUILD=$(git rev-list --count HEAD 2>/dev/null || date +%s)
APP="dist/Groove Cut.app"
rm -rf dist && mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/code"
cp mac/launcher.sh "$APP/Contents/MacOS/GrooveCut" && chmod +x "$APP/Contents/MacOS/GrooveCut"
cp -R groovecut "$APP/Contents/Resources/code/groovecut"
find "$APP" -name "__pycache__" -prune -exec rm -rf {} +
echo "$BUILD" > "$APP/Contents/Resources/code/BUILD"
cp mac/GrooveCut.icns "$APP/Contents/Resources/GrooveCut.icns"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Groove Cut</string>
  <key>CFBundleDisplayName</key><string>Groove Cut</string>
  <key>CFBundleIdentifier</key><string>club.groove.groovecut</string>
  <key>CFBundleVersion</key><string>$BUILD</string>
  <key>CFBundleShortVersionString</key><string>0.17.4</string>
  <key>CFBundleExecutable</key><string>GrooveCut</string>
  <key>CFBundleIconFile</key><string>GrooveCut</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>LSMinimumSystemVersion</key><string>10.15</string>
  <key>LSUIElement</key><true/>
</dict></plist>
PLIST
(cd dist && rm -f GrooveCut.zip && zip -qry GrooveCut.zip "Groove Cut.app")
echo "OK : dist/GrooveCut.zip (build $BUILD)"

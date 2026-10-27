#!/bin/bash
# Builds dist/LeavesTrack.app and dist/LeavesTrack-<version>-mac-arm64.dmg  (run on a Mac, from any folder)
#   pip install -r requirements.txt pyinstaller pywebview
#   bash packaging/build_mac.sh
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION=$(python -c "import leavestrack; print(leavestrack.__version__)")
ARCH=$(uname -m)
mkdir -p build log dist

echo "== icon"
python packaging/make_icon.py build/icon_1024.png
ICONSET=build/LeavesTrack.iconset
rm -rf "$ICONSET"; mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s build/icon_1024.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2))
  sips -z $d $d build/icon_1024.png --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o build/LeavesTrack.icns

echo "== app bundle"
rm -rf dist/LeavesTrack dist/LeavesTrack.app
pyinstaller --noconfirm --clean packaging/leavestrack.spec --distpath dist --workpath build/pyi > log/pyinstaller.log 2>&1 \
  || { tail -40 log/pyinstaller.log; exit 1; }
codesign --force --deep --sign - dist/LeavesTrack.app      # ad-hoc signature (required to run on Apple silicon)

echo "== self-test"
dist/LeavesTrack.app/Contents/MacOS/LeavesTrack --selftest | tee log/selftest.log

echo "== disk image"
STAGE=build/dmg
rm -rf "$STAGE"; mkdir -p "$STAGE"
cp -R dist/LeavesTrack.app "$STAGE/"
ln -s /Applications "$STAGE/Applications"
cp packaging/HOW_TO_INSTALL.txt "$STAGE/How to install.txt"
cp LICENSE "$STAGE/License.txt"
DMG="dist/LeavesTrack-${VERSION}-mac-${ARCH}.dmg"
rm -f "$DMG"
hdiutil create -volname "LeavesTrack ${VERSION}" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
echo "built $DMG ($(du -h "$DMG" | cut -f1))"

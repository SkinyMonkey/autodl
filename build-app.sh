#!/bin/sh
# Builds dist/autodl.app and dist/autodl-macos-<arm64|intel>.dmg: Python, Tk and ffmpeg inside (slskd and
# rbxport are downloaded on first run, latest version). Used by .github/workflows/release.yml; runs locally too.
set -eu
cd "$(dirname "$0")"
rm -rf build dist

# uv's Python looks for Tcl/Tk in the venv; PyInstaller's Tk hook needs the real location.
base=$(uv run python -c "import sys; print(sys.base_prefix)")
export TCL_LIBRARY="$(ls -d "$base"/lib/tcl[89].* | tail -1)" TK_LIBRARY="$(ls -d "$base"/lib/tk[89].* | tail -1)"

uv run --with pyinstaller pyinstaller --noconfirm --windowed --name autodl \
  --osx-bundle-identifier com.skinymonkey.autodl \
  --collect-all yt_dlp --collect-all ytmusicapi --collect-all imageio_ffmpeg \
  autodl/app.py

codesign --force --deep -s - dist/autodl.app

mkdir -p build/dmg
cp -R dist/autodl.app build/dmg/
ln -s /Applications build/dmg/Applications
dmg="dist/autodl-macos-$([ "$(uname -m)" = arm64 ] && echo arm64 || echo intel).dmg"
hdiutil create -quiet -volname autodl -srcfolder build/dmg -format UDZO "$dmg"
echo "built dist/autodl.app and $dmg"

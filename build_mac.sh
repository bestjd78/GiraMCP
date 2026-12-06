#!/bin/bash
# Baut „Gira MCP.app“ (eine App, zwei Rollen: MCP-Server für Claude und App mit Menüleisten-Symbol).
# Muss auf einem Mac laufen. Voraussetzung: Python 3.11+ (anderer Interpreter: PYTHON=/pfad/python3 ./build_mac.sh).
# Gebaut wird in ~/Library/Caches (nicht im Repo: auf Netzlaufwerken scheitert codesign oft); nur das Zip landet in dist/.
set -euo pipefail
[ "$(uname -s)" = "Darwin" ] || { echo "Nur unter macOS." >&2; exit 1; }

ROOT="$(cd "$(dirname "$0")" && pwd)"
WORK="${GIRA_BUILD_DIR:-$HOME/Library/Caches/gira-mcp-build}"
PY="${PYTHON:-python3.12}"
APP="$WORK/dist/Gira MCP.app"
VPY="$WORK/venv/bin/python"

[ -x "$VPY" ] || "$PY" -m venv "$WORK/venv"
"$VPY" -m pip install -q --upgrade pip
# cryptography nur als fertiges Wheel: selbst gebaut (Intel) passt es nicht zur OpenSSL im Bundle
"$VPY" -m pip install -q --only-binary=cryptography "$ROOT[app]" "mcp[cli]>=2,<3" pyinstaller

cd "$ROOT"
"$VPY" -c "from gira_mcp.app import _icon_image; _icon_image('#2fb36d').resize((1024, 1024)).save('$WORK/icon.png')"
VERSION="$("$VPY" -c "import tomllib; print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])")"

rm -rf "$WORK/dist" "$WORK/work"
"$VPY" -m PyInstaller --noconfirm --windowed --onedir --name gira-mcp \
  --osx-bundle-identifier local.giramcp.app --icon "$WORK/icon.png" \
  --collect-all mcp --collect-all mcp_types --hidden-import pystray._darwin \
  --add-data "$ROOT/gira_mcp/ui.html:gira_mcp" --paths "$ROOT" \
  --workpath "$WORK/work" --specpath "$WORK" --distpath "$WORK/dist" "$ROOT/gira_exe.py"
mv "$WORK/dist/gira-mcp.app" "$APP"

# Info.plist: nur Menüleiste (kein Dock-Symbol), Begründung für den Zugriff aufs Heimnetz
"$VPY" - "$APP/Contents/Info.plist" "$VERSION" <<'PYEOF'
import plistlib, sys
path, version = sys.argv[1], sys.argv[2]
with open(path, "rb") as fh:
    p = plistlib.load(fh)
p.update(CFBundleName="Gira MCP", CFBundleDisplayName="Gira MCP", CFBundleShortVersionString=version,
         CFBundleVersion=version, LSUIElement=True,
         NSLocalNetworkUsageDescription="Gira MCP verbindet sich mit deinem Gira X1 im Heimnetz.")
with open(path, "wb") as fh:
    plistlib.dump(p, fh)
PYEOF

codesign --force --deep -s - "$APP"          # ad-hoc (nach der Plist-Änderung nötig)
codesign --verify --deep --strict "$APP"
"$VPY" tests/smoke_exe.py "$APP/Contents/MacOS/gira-mcp" --server

mkdir -p "$ROOT/dist"
ZIP="$ROOT/dist/GiraMCP-mac-$(uname -m).zip"
rm -f "$ZIP"
ditto -c -k --keepParent "$APP" "$ZIP"
echo "Fertig: $ZIP  (entpacken und „Gira MCP.app“ nach /Programme ziehen)"

#!/bin/bash
# Gira MCP für macOS installieren oder aktualisieren.
#
#   curl -fsSL https://raw.githubusercontent.com/bestjd78/GiraMCP/main/install_mac.sh | bash
#
# Legt an:
#   ~/Library/Application Support/GiraMCP/venv         Python-Umgebung mit Server und App
#   ~/Library/Application Support/GiraMCP/config.toml  Zugangsdaten (legt die App beim ersten Start an)
#   ~/Applications/Gira MCP.app                         die App (Menüleisten-Symbol + Fenster im Browser)
# und startet die App. Dort: Einstellungen → X1 eintragen → „In Claude eintragen“ → Claude neu starten.
#
# Erneut ausführen = aktualisieren (config.toml bleibt). Entfernen: … | bash -s -- --uninstall
set -euo pipefail

SOURCE="${GIRA_MCP_SOURCE:-https://github.com/bestjd78/GiraMCP/archive/refs/heads/main.zip}"
DIR="$HOME/Library/Application Support/GiraMCP"
VENV="$DIR/venv"
CONFIG="$DIR/config.toml"
APP="$HOME/Applications/Gira MCP.app"
AGENT="$HOME/Library/LaunchAgents/local.giramcp.app.plist"

say()  { printf '\033[1m==>\033[0m %s\n' "$*"; }
fail() { printf '\033[31mFehler:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || fail "Dieses Skript ist für macOS."

stop_app() { pkill -f "gira_mcp.app" 2>/dev/null || true; }

if [ "${1:-}" = "--uninstall" ]; then
  stop_app
  launchctl unload "$AGENT" 2>/dev/null || true
  rm -rf "$VENV" "$APP" "$AGENT"
  say "Entfernt. Zugangsdaten und Protokoll liegen noch in: $DIR"
  say "Den Eintrag „gira-x1“ in Claude entfernst du in ~/Library/Application Support/Claude/claude_desktop_config.json."
  exit 0
fi

# ---------- Python 3.11+ finden ----------
PY=""
for c in python3.13 python3.12 python3.11 python3 \
         /opt/homebrew/bin/python3 /usr/local/bin/python3 \
         /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
  p="$(command -v "$c" 2>/dev/null || true)"
  [ -n "$p" ] || continue
  if "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then PY="$p"; break; fi
done
if [ -z "$PY" ]; then
  fail "Python 3.11 oder neuer fehlt (macOS bringt nur 3.9 mit).
  Installieren mit Homebrew:  brew install python@3.12
  oder von https://www.python.org/downloads/macos/ – danach dieses Skript erneut ausführen."
fi
say "Python: $PY ($("$PY" -c 'import platform; print(platform.python_version())'))"

# ---------- Umgebung und Paket ----------
mkdir -p "$DIR"
stop_app
if [ ! -x "$VENV/bin/python" ]; then
  say "Lege Python-Umgebung an …"
  "$PY" -m venv "$VENV"
fi
say "Installiere Gira MCP (Server + App) …"
"$VENV/bin/python" -m pip install -q --upgrade pip
"$VENV/bin/python" -m pip install -q --upgrade "gira-mcp[app] @ $SOURCE"
"$VENV/bin/python" -m pip install -q --force-reinstall --no-deps "gira-mcp @ $SOURCE"   # immer den neuesten Stand
"$VENV/bin/python" -c 'import gira_mcp.server, gira_mcp.app' || fail "Installation unvollständig"

# ---------- App-Bundle ----------
say "Lege „Gira MCP.app“ in ~/Applications an …"
mkdir -p "$HOME/Applications"
rm -rf "$APP"
TMP_SCRIPT="$(mktemp -t giramcp).applescript"
cat > "$TMP_SCRIPT" <<EOF
-- Startet die Gira-MCP-App (Menüleisten-Symbol, Oberfläche im Browser). Läuft sie schon, öffnet sie nur das Fenster.
set py to "$VENV/bin/python"
set cfg to "$CONFIG"
set logf to "$DIR/app.log"
do shell script quoted form of py & " -m gira_mcp.app " & quoted form of cfg & " >> " & quoted form of logf & " 2>&1 &"
EOF
osacompile -o "$APP" "$TMP_SCRIPT"
rm -f "$TMP_SCRIPT"
ICON_PNG="$(mktemp -t giramcp).png"
if "$VENV/bin/python" -c "from gira_mcp.app import _icon_image; _icon_image('#2fb36d').resize((512, 512)).save('$ICON_PNG')" 2>/dev/null \
   && sips -s format icns "$ICON_PNG" --out "$APP/Contents/Resources/applet.icns" >/dev/null 2>&1; then
  touch "$APP"
fi
rm -f "$ICON_PNG"

# Autostart (falls in der App eingeschaltet) auf die neue Umgebung zeigen lassen
if [ -f "$AGENT" ]; then
  "$VENV/bin/python" -c "from pathlib import Path; from gira_mcp.app import set_autostart; set_autostart(True, Path('''$CONFIG'''))"
fi

say "Starte die App …"
open "$APP"
cat <<EOF

Fertig. Im Browser öffnet sich die Gira-MCP-App:
  1. Einstellungen: IP-Adresse, Benutzer und Passwort des X1 eintragen, „Vom Gerät holen“, „Speichern und testen“
  2. „In Claude eintragen“
  3. Claude komplett beenden (⌘Q) und neu öffnen – dann kennt Claude die Gira-Tools.

Später starten: „Gira MCP“ in ~/Applications (oder Spotlight). Protokoll der App: $DIR/app.log
EOF

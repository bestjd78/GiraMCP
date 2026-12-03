# Prompt für Claude Code auf dem Mac: native „Gira MCP.app“

So benutzen: auf dem Mac `git clone https://github.com/bestjd78/GiraMCP.git && cd GiraMCP`, dort `claude` starten und den
Block unten als erste Nachricht einfügen.

---

```text
Baue aus diesem Repo (GiraMCP, MCP-Server für den Gira X1) eine native macOS-App „Gira MCP.app“ – das Gegenstück zur
Windows-EXE. Arbeite selbstständig bis zum Ende, teste alles, und sag mir am Schluss, was ich noch tun muss.

## Ausgangslage (erst lesen: README.md, docs/APP-KONZEPT.md, gira_exe.py, gira_mcp/*.py, build_exe.ps1, tests/)
- gira_mcp/server.py: MCP-Server (Python MCP SDK 2.x, stdio) mit 8 Tools; liest config.toml bei jeder Änderung neu.
- gira_mcp/app.py + ui.html: lokale Oberfläche (127.0.0.1:8765, Token + Host-Prüfung), Tray-Symbol per pystray,
  Einstellungen (X1-Zugang, Fingerabdruck holen, „In Claude eintragen“, Autostart per LaunchAgent unter macOS).
- gira_exe.py: EINE ausführbare Datei, zwei Rollen – Claude startet sie als MCP-Server (stdin = Pipe, Pfad zur config.toml
  als Argument), Doppelklick startet die App. Unter Windows per PyInstaller (build_exe.ps1, .github/workflows/windows-exe.yml).
- install_mac.sh installiert bisher nur in ein venv + AppleScript-Starter. Das soll die echte App ersetzen (Skript bleibt als
  Alternative für Entwickler).
- Wichtig: Änderungen an der Menüleiste nur vom Hauptthread (AppKit), sonst beendet macOS den Prozess – run_tray nutzt dafür
  bereits PyObjCTools.AppHelper.callAfter.

## Ziel
1. `build_mac.sh` baut mit PyInstaller (Python 3.12 im venv unter ~/Library/Caches/gira-mcp-build, NICHT im Repo-Ordner)
   `dist/Gira MCP.app` (onedir/.app-Bundle, --windowed) und daraus `dist/GiraMCP-mac.zip` (ditto -c -k --keepParent).
   Wenn möglich universal2, sonst arm64. Icon als .icns aus `_icon_image()` (sips/iconutil).
2. Info.plist: CFBundleIdentifier local.giramcp.app, LSUIElement = true (nur Menüleiste, kein Dock-Symbol),
   NSLocalNetworkUsageDescription (macOS 15 fragt sonst nicht nach Zugriff aufs Heimnetz → X1 unter 192.168.178.x nicht
   erreichbar), CFBundleShortVersionString aus pyproject.
3. Rollen-Erkennung in gira_exe.py für macOS korrigieren: Beim Start aus dem Finder ist stdin /dev/null (nicht None, kein TTY)
   → würde heute als Server starten. Lösung: „In Claude eintragen“ trägt unter macOS ausdrücklich `--server` plus Config-Pfad
   ein; ohne `--server` startet die App. Windows-Verhalten darf sich nicht ändern.
4. Konfiguration unter macOS (frozen) standardmäßig in ~/Library/Application Support/GiraMCP/config.toml, nie im Bundle.
   Protokoll/Heartbeat liegen daneben (data_dir). Ein bestehendes ~/Library/Application Support/GiraMCP vom
   install_mac.sh weiterverwenden.
5. „In Claude eintragen“ muss den Pfad zur Binärdatei im Bundle eintragen
   (…/Gira MCP.app/Contents/MacOS/gira-mcp mit args ["--server", "<config>"]) in
   ~/Library/Application Support/Claude/claude_desktop_config.json (Backup wie bisher). Autostart-LaunchAgent soll ebenfalls
   die Bundle-Binärdatei starten (mit --app --no-window), nicht python -m.
6. Fenster: statt Browser-Tab ein echtes App-Fenster. Prüfe pywebview (WKWebView) – Fenster muss auf dem Hauptthread laufen,
   zusammen mit dem pystray-Icon (beide wollen die NSApplication-Runloop; ggf. pystray weglassen und das Statusmenü direkt
   per PyObjC/rumps bauen). Wenn das nicht sauber geht: Chrome/Edge im --app-Modus, sonst Standardbrowser.
   Entscheide, begründe kurz, und halte es robust: ein Fehler im Fenster/Symbol darf die Oberfläche nicht abschießen.
7. Passwort optional im macOS-Schlüsselbund statt in der config.toml (keyring oder `security`), mit Rückfall auf die Datei;
   Windows unverändert. Nur wenn es ohne großen Umbau geht – sonst als nächsten Schritt notieren.
8. Signieren: ad-hoc (`codesign --force --deep -s -`), damit die App lokal ohne Gatekeeper-Probleme läuft. Im README
   beschreiben, wie man eine heruntergeladene App freigibt (xattr -dr com.apple.quarantine …) und dass Notarisierung eine
   Apple-Developer-ID bräuchte.
9. GitHub Actions: .github/workflows/mac-app.yml (macos-latest) – Tests, Build, Smoke-Test, Zip als Artefakt.
10. README: Abschnitt „macOS-App“ (Bauen, Installieren nach /Applications, Einrichten, Claude neu starten mit ⌘Q, Rechte für
    lokales Netzwerk unter Systemeinstellungen → Datenschutz & Sicherheit → Lokales Netzwerk).

## Prüfen (alles muss grün sein, Ergebnisse berichten)
- `python -m pytest -q` (alle bestehenden Tests + neue für Rollen-Erkennung, Config-Pfad macOS, Claude-Eintrag mit --server).
- `python tests/smoke_exe.py "dist/Gira MCP.app/Contents/MacOS/gira-mcp"` (MCP-Server über stdio, 8 Tools) – ggf. Smoke-Test
  so erweitern, dass er `--server` übergibt.
- App per `open "dist/Gira MCP.app"` starten: Menüleisten-Symbol erscheint, Fenster öffnet, Oberfläche bleibt nach 2 Minuten
  erreichbar (curl auf /api/ping), Statussymbol wechselt die Farbe ohne Absturz; Log in ~/Library/Application Support/GiraMCP/app.log.
- Zweiter Doppelklick öffnet nur das Fenster der laufenden Instanz.
- Gegen den echten X1 nur lesen (gira_status, gira_read_values), niemals schreiben. Zugangsdaten trage ich selbst in der App ein;
  das Passwort nie ausgeben, nie committen (config.toml ist in .gitignore).

## Regeln
- Das Repo kann auf einem NAS liegen (SMB unter /Volumes/…). Dann venv, PyInstaller-work UND die fertige App lokal bauen
  (z. B. ~/Library/Caches/gira-mcp-build/{venv,work,dist}); codesign scheitert auf Netzlaufwerken oft an erweiterten
  Attributen („resource fork … detritus not allowed“). Nur das Zip darf danach nach dist/ im Repo kopiert werden.
- Windows-Build und -Tests nicht kaputt machen (build_exe.ps1/gira_exe.py-Verhalten unter Windows identisch lassen).
- Kleine, nachvollziehbare Commits auf main, am Ende pushen.
- Wenn du an einer Stelle eine Entscheidung von mir brauchst (z. B. Developer-ID), frag gezielt, sonst mach weiter.
```

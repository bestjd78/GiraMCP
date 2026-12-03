# Gira MCP als richtige Windows-App – Ideensammlung

Stand: 03.12.2026. Grundlage: Test gegen den echten X1 (Firmware 3.0.52, API v3), Gira IoT REST API v2/v3.

## 1. Werte ohne Status („anfragen“)

**Befund am X1:** 35 von 117 lesbaren Datenpunkten liefern `""`. Zwei Gruppen:

| Gruppe | Beispiele | Ursache |
|---|---|---|
| Reine Befehle | Trigger, Szenen (`Scene`, `Execute`), `Shift`, Sonos-Texte ohne Wiedergabe | Haben keinen Status. Laut Kanaltabelle der Doku nicht lesbar (`-W-`), der X1 meldet trotzdem `canRead`. |
| Fehlende Rückmeldung | Jalousie-Position (4 von 5, Küche geht), `Heating` aller 7 Heizkreise, Markise (Behang/Volant/Alarm), Handy Präsenz, Heizung KiZi 1 sperren | Der X1 hat seit dem Start kein Telegramm auf der Status-GA gesehen. |

**Kann der Server Werte vom Bus anfragen (GroupValueRead)?** Nein. Die Gira IoT REST API kennt nur Werte lesen
(`GET /values`, liefert den im X1 gespeicherten Wert), Werte schreiben und Callbacks. Einen Lese-Request auf den Bus gibt es nicht.

**Was hilft:**
1. **Im Projekt (GPA/ETS):** am Datenpunkt die Initialisierung „vom Bus lesen“ wählen und in der ETS am sendenden
   Kommunikationsobjekt das **L-Flag** setzen. Genau ein Gerät pro GA darf antworten. Danach fragt der X1 beim Start selbst an.
   Die Jalousie Küche zeigt, dass es geht. Bei den anderen fehlt vermutlich das L-Flag oder die Status-GA.
2. **Im Server (umsetzbar):**
   - Leere Werte unterscheiden: `command_only` (Befehl, hat nie einen Status) gegenüber `no_status_yet`
     („noch keine Rückmeldung, im GPA/ETS L-Flag bzw. ‚vom Bus lesen‘ prüfen“).
   - Diagnose-Tool `gira_diagnose`: listet alle Datenpunkte ohne Status mit Hinweis, was im Projekt zu prüfen ist.
   - **Callbacks (§4.4–4.7)**: Der X1 meldet jede Wertänderung per HTTPS an die App. Werte kommen dann sofort an,
     und die App kann „zuletzt geändert vor 3 min“ anzeigen. Voraussetzung: Die App läuft im Hintergrund mit einem
     kleinen HTTPS-Endpunkt, und die Windows-Firewall lässt den X1 durch.

## 2. Aufbau: eine EXE, zwei Rollen

```
gira-mcp.exe            (Doppelklick)       → App-Fenster + Tray-Symbol
gira-mcp.exe config.toml (von Claude gestartet, stdin = Pipe) → MCP-Server wie bisher
```

Beide Rollen teilen sich `%LOCALAPPDATA%\GiraMCP\` (bzw. den EXE-Ordner):
- `config.toml`: Einstellungen und Rechte. Der **Server liest sie bei jeder Anfrage neu**, wenn sich die Datei geändert hat.
  Das heißt: **kein Claude-Neustart mehr** nach Änderungen.
- `activity.jsonl`: Protokoll jeder Tool-Nutzung (Zeit, Client, Tool, Ziel, Ergebnis, Dauer). Die App zeigt es live an.
- `state.json`: Schalter wie „MCP an/aus“ und Notaus.

## 3. Funktionen der App (Ideen, nach Nutzen sortiert)

### Kern (MVP)
- **Tray-Symbol** mit Ampel: grün = X1 verbunden, gelb = MCP pausiert, rot = Fehler. Menü: App öffnen, MCP an/aus,
  Schreiben an/aus, Protokoll, Beenden.
- **Hauptschalter MCP an/aus:** Im Aus-Zustand antworten alle Tools mit „vom Betreiber pausiert“. Claude muss nicht neu starten.
- **Rechte-Matrix** pro Funktion bzw. Datenpunkt mit drei Stufen: *verborgen* / *lesen* / *lesen + schreiben*. Mit
  Suchfeld und Gruppierung nach Raum. Ersetzt das Abtippen von UIDs in `config.toml`. Standard: alles lesen, nichts schreiben.
- **Live-Protokoll:** „11:42 Claude Desktop → gira_read_values(query=co2) → 3 Werte, 180 ms“, Schreibvorgänge farbig
  hervorgehoben, Filter (nur Schreiben, nur Fehler), Export als CSV.
- **Verbindung einrichten:** Assistent für IP (mit Suche im Netz nach Port 443 + `/api/v3/`), Benutzer, Passwort,
  Test-Knopf und **Zertifikat per Klick übernehmen** (Fingerabdruck holen und speichern, statt `insecure_skip_verify`).
- **Passwort im Windows-Anmeldeinformationsspeicher** (Credential Manager) statt im Klartext in `config.toml`.
- **„In Claude eintragen“-Knopf:** findet `claude_desktop_config.json` (auch Store-Version) und trägt den Server ein,
  mit Sicherung. Dasselbe für Claude Code (`claude mcp add`).

### Sicherheit beim Schreiben
- **Bestätigung pro Schreibvorgang** (optional): Windows-Benachrichtigung „Claude möchte ‚Licht Küche Decke‘ auf 40 % setzen“
  mit Erlauben/Ablehnen. Bei Ablehnung oder Zeitablauf wird nichts geschrieben.
- **Ratenbegrenzung** (z. B. max. 10 Schreibvorgänge pro Minute) und **Zeitfenster** (Schreiben nur 6–23 Uhr).
- **Wertgrenzen pro Datenpunkt** (Heizung Soll 16–24 °C, Jalousie nur 0/100 %).
- **Notaus:** ein Klick im Tray sperrt Schreiben sofort.
- **Nur-Lesen-Modus für bestimmte Clients** (Claude Desktop ja, andere MCP-Clients nein). Der Client-Name kommt aus dem MCP-`initialize`.

### Komfort
- **Dashboard:** Kacheln je Raum mit aktuellen Werten (CO2-Ampel, Feuchte, Ist/Soll Heizung), automatisch aktualisiert.
- **Diagnose-Seite:** Datenpunkte ohne Status mit Erklärung (siehe 1), Firmware, API-Version, Antwortzeiten.
- **Verlauf:** CO2, Feuchte, Temperatur alle n Minuten in eine lokale SQLite-Datenbank schreiben. Neues MCP-Tool
  `gira_history` („Wie war der CO2-Wert heute Nacht im Schlafzimmer?“).
- **Hinweise:** Windows-Benachrichtigung bei CO2 > 1500 ppm, Feuchte > 65 % oder Verbindungsverlust.
- **Eigene Namen und Einheiten:** Einheiten für Energie (kWh/W/€) setzen und Funktionen für Claude umbenennen oder ausblenden
  (z. B. „Dezimalwertgeber“).
- **Autostart** mit Windows (nur das Tray-Symbol, kein Fenster) und **Update-Prüfung** gegen GitHub Releases.
- **MCP-Ressourcen/Prompts:** z. B. eine Ressource „Hausübersicht“ und einen Prompt „Raumklima prüfen“, damit Claude sie direkt anbietet.

## 4. Technik-Vorschlag

| Baustein | Wahl | Grund |
|---|---|---|
| Fenster | **pywebview** (Edge WebView2, auf Windows 11 vorinstalliert) | Oberfläche in HTML/CSS, sieht modern aus, ein Fenster ohne Browser |
| Tray | **pystray** + Pillow | Bewährt, läuft mit PyInstaller |
| Live-Daten | Datei-Protokoll (`activity.jsonl`) + Polling in der App | Server und App sind getrennte Prozesse, auch mehrere Claude-Instanzen schreiben ins selbe Protokoll |
| Passwort | `keyring` (Windows Credential Manager) | Kein Klartext auf Platte |
| Callbacks (später) | kleiner HTTPS-Server in der App (aiohttp/uvicorn, Zertifikat selbst erzeugt) | Push statt Polling |
| Build | PyInstaller `--windowed` für die App-Rolle, Icon, Versionsinfo, optional Inno-Setup-Installer | Echte Windows-App mit Startmenü-Eintrag |

Fallstricke:
- Eine `--windowed`-EXE hat unter Windows keine Konsole, stdio über Pipes funktioniert trotzdem.
  Das ist beim Bau zu prüfen; sonst zwei EXEs (`gira-mcp.exe` für den Server, `GiraMCP.exe` für die App).
- Neu erscheinende Schreibtools: Nach einer Freigabe muss Claude die Tool-Liste neu laden (`tools/list_changed`).
  Ob Claude Desktop das unterstützt, ist zu testen; sonst die Schreibtools immer anbieten und bei fehlender Freigabe ablehnen.

## 5. Vorschlag zur Reihenfolge
1. Server: Konfiguration ohne Neustart neu laden, Aktivitätsprotokoll, Hauptschalter, `command_only`/`no_status_yet`, `gira_diagnose`.
2. App-MVP: Tray + Fenster mit Status, MCP an/aus, Schreiben an/aus, Rechte-Matrix, Live-Protokoll.
3. Einrichtungsassistent (IP-Suche, Zertifikat, Passwort im Credential Manager, „In Claude eintragen“).
4. Schreib-Sicherheit (Bestätigung, Grenzen, Notaus).
5. Dashboard, Verlauf + `gira_history`, Benachrichtigungen.
6. Callbacks für Live-Werte.

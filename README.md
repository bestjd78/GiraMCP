# Gira X1 MCP-Server

Lokaler [MCP](https://modelcontextprotocol.io)-Server (Python, offizielles MCP SDK 2.x, Transport `stdio`), der einen Gira X1
über die **Gira IoT REST API** anbindet: Räume/Funktionen/Datenpunkte abfragen, Werte lesen und – nur nach ausdrücklicher
Freigabe – einzelne Datenpunkte schreiben (Licht, Dimmer, …).

Dazu gehört eine **Windows-App** (dieselbe `gira-mcp.exe`, per Doppelklick): Tray-Symbol mit Ampel, MCP an/aus, Schreiben an/aus,
Rechte pro Funktion/Datenpunkt, Live-Protokoll aller Claude-Aufrufe, Diagnose und Einrichtung – siehe [Die App](#die-app).

## Tools

| Tool | Zweck |
|---|---|
| `gira_status` | Erreichbarkeit, Firmware, API-Version, Anmeldung ok? (Fehler getrennt nach `tls`, `auth`, `connection`, `api`) |
| `gira_list_functions(room?, query?)` | Funktionen mit Raum, Typ und UID; `room` = Teilstring im Raumpfad, `query` = Wörter, die alle in Name oder Raum vorkommen |
| `gira_get_datapoints(function_uid)` | Datenpunkte mit UID, Name, sprechendem Namen, Datentyp, Einheit, Operationen `read`/`write`/`event`, `write_enabled` |
| `gira_read_value(uid)` | aktueller Wert eines Datenpunkts mit Zahl, Einheit und Anzeige (z. B. `1792 ppm`, `ein`) |
| `gira_read_values(query?, room?, function_uids?, limit=40)` | viele Werte auf einmal, z. B. `query="co2"`, `query="feuchte"`, `room="Zentral / Heizung"`; eine Anfrage pro Funktion |
| `gira_diagnose()` | alle Datenpunkte einmal lesen: wie viele haben einen Wert, wie viele sind reine Befehle, welche liefern (noch) keinen Status |
| `gira_write_value(uid, value)` | schreibt – **nur wenn Schreiben eingeschaltet und der Datenpunkt freigegeben ist** (siehe unten) |
| `gira_set(function, value, datapoint?)` | wie oben, aber per Funktionsname statt UID, z. B. `function="Licht Küche Decke", datapoint="Brightness", value=40` |

**Status leerer Werte** (`status` in jeder Leseantwort): `ok`; `command_only` = reiner Befehl ohne Status (Trigger, Szene, Step-Up-Down …);
`no_status_yet` = der X1 hat seit seinem Start keinen Wert bekommen. Die API kann **keinen Wert vom Bus anfordern** (kein GroupValueRead);
Abhilfe im Projekt: in der ETS am Status-Objekt das L-Flag setzen und im GPA die Initialisierung „vom Bus lesen“ wählen.
Der X1 (Firmware 3.0) beantwortet den Einzelabruf eines solchen Datenpunkts mit HTTP 500 „Get value failed“; das wird als `no_status_yet` gemeldet.

**Einheiten** liefert die API nicht. Sie werden abgeleitet: aus dem Datentyp (`Temperature` → °C, `Percent` → %, `Lux` → lx), bei
`Float`/`Integer` aus dem Funktionsnamen (CO2 → ppm, Luftfeuchte/Feuchtigkeit → %, Temperatur → °C, Wind → m/s). Unbekannt bleibt `null`.
**Sprechende Namen**: Funktionen mit einem Datenpunkt heißen wie die Funktion, sonst `Funktion – Datenpunkt`. Nutzen mehrere Funktionen
denselben Datenpunkt (am X1 z. B. `Bad CO2` und `CO2 Bad`), liefert `gira_read_values` ihn einmal, die anderen stehen unter `also`.
**Abweichung von der Doku:** Der X1 (Firmware 3.0) nennt die Ist-Temperatur der Heizkanäle `Current` statt `Temperature`; das wird als
Alias behandelt. In `uiconfig` stehen unter `locations[].functions` reine UID-Strings.

## Installation

### macOS – native App (ohne Python)

1. Bei GitHub unter **Actions → mac-app** den letzten grünen Lauf öffnen und das Artefakt laden: `GiraMCP-mac-arm64`
   (Apple Silicon, M1 und neuer) oder `GiraMCP-mac-x86_64` (Intel). Alternativ auf dem Mac selbst bauen: `./build_mac.sh`.
2. Entpacken und **Gira MCP.app** in den Ordner **Programme** ziehen.
3. Die App ist nur ad-hoc signiert (für eine Notarisierung bräuchte es eine Apple-Developer-ID). Eine heruntergeladene App
   deshalb einmal im Terminal freigeben: `xattr -dr com.apple.quarantine "/Applications/Gira MCP.app"`
4. Starten (Symbol in der Menüleiste, kein Dock-Symbol). Unter **Einstellungen** den X1 eintragen, **In Claude eintragen**,
   Claude mit ⌘Q beenden und neu öffnen. Fragt macOS nach Zugriff auf das lokale Netzwerk: erlauben
   (Systemeinstellungen → Datenschutz & Sicherheit → Lokales Netzwerk).

Konfiguration und Protokoll: `~/Library/Application Support/GiraMCP/`. Die Oberfläche öffnet in Chrome oder Edge als eigenes
Fenster, sonst im Standardbrowser. Wer vorher `install_mac.sh` benutzt hat, entfernt diese Variante zuerst mit `--uninstall`.

### macOS – mit dem Installer

Im Terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/bestjd78/GiraMCP/main/install_mac.sh | bash
```

Das Skript legt unter `~/Library/Application Support/GiraMCP` eine Python-Umgebung an (braucht Python ≥ 3.11, z. B.
`brew install python@3.12`), installiert Server und App, legt `~/Applications/Gira MCP.app` an und startet sie. In der App
(Menüleisten-Symbol, Oberfläche im Browser): Einstellungen → IP, Benutzer, Passwort → „Vom Gerät holen“ → „Speichern und testen“ →
„In Claude eintragen“, dann Claude mit ⌘Q beenden und neu öffnen. Erneut ausführen aktualisiert (die `config.toml` bleibt);
`… | bash -s -- --uninstall` entfernt alles außer Zugangsdaten und Protokoll. Der Mac muss den X1 erreichen, also im Heimnetz
oder per VPN verbunden sein.

### Von Hand (macOS/Linux, Entwicklung)

Voraussetzung: Python ≥ 3.11 (das MCP SDK 2.x verlangt es). Das virtuelle Environment bitte auf einer lokalen Platte anlegen
(auf Netzlaufwerken/SMB geht beim Installieren leicht etwas kaputt):

```bash
python3.12 -m venv ~/.venvs/gira-mcp
~/.venvs/gira-mcp/bin/pip install -e ".[test,app]"
cp config.example.toml config.toml && chmod 600 config.toml
```

## Konfiguration (`config.toml`, wird nicht eingecheckt)

Siehe [config.example.toml](config.example.toml). Pfad: erstes Argument, sonst `GIRA_MCP_CONFIG`, sonst `config.toml` im Projektordner.
Das Passwort darf stattdessen in `GIRA_PASSWORD` stehen.

**TLS.** Der X1 hat ein selbstsigniertes Zertifikat; die Gira-Doku verlangt deshalb vom Client, die Prüfung zu überspringen
(v3 §1 / v2 §1). Statt blind zu überspringen gibt es zwei Varianten (eine ist Pflicht, sonst startet der Server nicht):

* `ca_file`: PEM-Datei des X1-Zertifikats als einziger Vertrauensanker (Hostname wird nicht geprüft, das Zertifikat schon).
  Beispiel zum Holen: `openssl s_client -connect 192.168.1.50:443 </dev/null | openssl x509 > x1.pem`
* `fingerprint_sha256`: SHA-256-Fingerabdruck. Der Server holt das Zertifikat, vergleicht, und vertraut danach genau diesem
  Zertifikat (Fingerabdruck anzeigen: `openssl x509 -in x1.pem -noout -fingerprint -sha256`).
* `insecure_skip_verify = true`: keine Prüfung, nur zum Ausprobieren.

**Schreiben** ist aus. Geschrieben wird erst, wenn `[write] enabled = true` ist **und** der Datenpunkt in `datapoints = ["a02b", …]` steht
(**Datenpunkt**-UIDs, nicht Funktions-UIDs; siehe `gira_get_datapoints`), und nur wenn die API ihn als `canWrite` meldet. Die Schreibtools
sind immer gelistet, damit eine Freigabe ohne Neustart von Claude wirkt; ohne Freigabe lehnen sie ab.

**Weitere Abschnitte** (pflegt normalerweise die App):
```toml
[mcp]
enabled = true            # Hauptschalter; false = alle Tools außer gira_status antworten „pausiert“
[access]
hidden = ["a00i"]         # Funktionen, die Claude nicht sieht
```

**Kein Neustart nötig:** Der Server liest `config.toml` bei jedem Tool-Aufruf neu, wenn sich die Datei geändert hat. Ist die neue Datei
fehlerhaft, bleibt die letzte gültige aktiv (`gira_status` meldet dann `config_warning`).

## Start

```bash
~/.venvs/gira-mcp/bin/python -m gira_mcp /absoluter/pfad/config.toml
```

### Anbindung an einen MCP-Client (Claude Desktop / Claude Code)

```json
{
  "mcpServers": {
    "gira-x1": {
      "command": "/Users/DEINNAME/.venvs/gira-mcp/bin/python",
      "args": ["-m", "gira_mcp", "/Volumes/personal_folder/projects/KNX-Gira/GiraMCP/config.toml"],
      "cwd": "/Volumes/personal_folder/projects/KNX-Gira/GiraMCP"
    }
  }
}
```

Claude Code: `claude mcp add gira-x1 -- ~/.venvs/gira-mcp/bin/python -m gira_mcp /pfad/zur/config.toml`

## Tests

```bash
~/.venvs/gira-mcp/bin/python -m pytest -q
```

Die Tests laufen gegen einen simulierten X1 ([tests/fake_x1.py](tests/fake_x1.py), HTTPS mit selbstsigniertem Zertifikat, v3 und v2).
Sie decken ab: Anmeldung, Funktionsliste inkl. Raumfilter, Lesen, v2-Fallback, Token-Erneuerung, Auth-/TLS-/Verbindungsfehler,
Schreibsperre, freigegebene Schreibvorgänge samt Wertprüfung, Schreiben per Name (`gira_set`), Sammelabfrage mit Einheiten
und zusammengefassten Datenpunkten (`gira_read_values`), Status leerer Werte und `gira_diagnose`, Neuladen der Konfiguration ohne
Neustart (Hauptschalter, verborgene Funktionen, Schreibfreigabe), Aktivitätsprotokoll, die App-API ([tests/test_app.py](tests/test_app.py):
Token- und Host-Prüfung, Rechte, Schalter, Einstellungen, Fingerabdruck, Eintrag in Claude) und einen echten `stdio`-Start des Servers.

## Welche API-Version? (Abschnittsverweise)

Der Server probiert `GET /api/v3/`; nur bei **404** (laut v3 §2.2 die Antwort auf eine nicht unterstützte Version) wird
`GET /api/v2/` genutzt. Netzwerk-, TLS- oder sonstige Fehler führen **nicht** zum Fallback.

| Thema | v3 (Doku vom 2026-08-31) | v2 (Doku vom 01.07.2020) |
|---|---|---|
| Firmware / Geräte (§1) | X1 **4.0**, Gira One Server 4.0 | X1 **2.4**, HomeServer/FacilityServer 4.10 (laut v3 §1 bleiben die HomeServer bei v2) |
| Verfügbarkeitscheck (§3) | `GET /api/v3/`, ohne Anmeldung; Antwort zusätzlich `uidLength` | `GET /api/v2/`, ohne Anmeldung; `info`, `version`, `deviceName`, `deviceType` (`GIGSRVKX02` = X1), `deviceVersion` |
| Registrierung (§4.2) | `POST /api/v3/clients`, Basic-Auth, Body `{"client": "<URN>"}` → `201 {"token": …}`; gleiche Kombination Benutzer+Client ergibt denselben Token | identisch |
| Token-Übermittlung (§2.3) | `Authorization: Bearer <token>` **oder** `?token=`; Header hat Vorrang | **nur** `?token=<token>` in der URL |
| Fehlercodes (§2) | `invalidToken` = HTTP **401**; neu `429 tooManyRequests` (Rate-Limit für fehlgeschlagene Logins); 403/405 entfallen | `invalidToken` = HTTP **422** (!); 403/405 in der Tabelle |
| Projektkonfiguration (§5.2) | `GET /api/v3/uiconfig?expand=dataPointFlags,locations,…`; neu `iconID`, `scenes` | gleicher Aufruf ohne `iconID`/`scenes` |
| Konfigurationsstand (§5.1) | `GET /uiconfig/uid` | identisch |
| Werte lesen (§6.1) | `GET /values/<uid>` (Datenpunkt oder Funktion); Werte immer als JSON-String | identisch |
| Werte schreiben (§6.2/6.3) | `PUT /values/<uid>` mit `{"value": …}` bzw. `PUT /values`; String oder Primitiv | identisch (`value` ohne Anführungszeichen dokumentiert) |
| Datentypen (§10.2 v3 / §9.2 v2) | Tabelle Kanal → Datenpunkt → Typ, R/W/E | analog |

Verwendet werden ausschließlich diese dokumentierten Aufrufe. Nicht genutzt: Callbacks (§4.4–4.7), Abmelden (§4.3), Reporting (v3 §7), Lizenzen.

Ableitung für den Server:
* **Datentyp** eines Datenpunkts: kommt aus der Kanaldefinitionstabelle (v3 §10.2, in [gira_mcp/channels.py](gira_mcp/channels.py) aus der PDF
  erzeugt), da die UI-Konfiguration selbst keinen Typ liefert. **Operationen** (`canRead/canWrite/canEvent`) kommen vom Gerät (`expand=dataPointFlags`).
* **Wertebereiche**: Die Doku nennt nur Typnamen, keine Zahlenbereiche. Geprüft wird konservativ:
  `Bool/Switch/Binary/Trigger/UpDown` → 0/1, `Percent` → 0–100, `Byte` → 0–255, `DWord` → 0–2³²−1, `Integer` → ganze Zahl,
  `Float/Temperature/Lux` → endliche Zahl. Alle anderen oder unbekannte Typen (`Percentage`, `Json`, `String`, `Scene`, …) werden **nicht geschrieben**.

## Sicherheit

* Standard ist Lesemodus; geschrieben wird nur mit `enabled = true` und UID-Freigabeliste.
* Die App ist nur auf `127.0.0.1` erreichbar und nur mit einem zufälligen Token (steht in der URL, die sie selbst öffnet); fremde `Host`-Header
  werden abgewiesen (Schutz gegen DNS-Rebinding). Das Passwort wird nie an die Oberfläche zurückgegeben.
* Jeder Tool-Aufruf landet in `activity.jsonl` (neben der `config.toml`, rotiert bei ~2 MB) – ohne Passwort oder Token.
* UIDs werden gegen `^[a-z][a-z0-9]{1,15}$` geprüft (kein Einschleusen von Pfaden in die URL).
* Passwort und Token erscheinen weder in MCP-Antworten noch in Logs (Fehlertexte werden bereinigt, `httpx`-Request-Logging ist aus, ein Log-Filter
  maskiert `token=…`/`Bearer …`). Logs gehen nur nach stderr, stdout gehört dem MCP-Protokoll. Bei v2 steht der Token trotzdem in der URL der
  Anfrage an den X1 (so verlangt es die API) – das ist im LAN sichtbar, aber verschlüsselt (TLS).
* Fehlgeschlagene Logins werden vom X1 pro IP gedrosselt (v3 §2); bei falschem Passwort wird deshalb nicht automatisch wiederholt.

## Grenzen

* Es gibt nur lokal getestete Kombinationen mit dem Simulator; die Tabelle der Kanaltypen stammt aus v3. Auf einem X1 mit v2 (Firmware 2.4)
  können Kanal-/Datenpunktnamen abweichen; dann ist der Typ `null`, Lesen funktioniert, Schreiben wird abgelehnt.
* Die v2-PDF wurde für die Endpunkte (§2–§7) ausgewertet, die Kanaltabelle §9.2 nicht Zeile für Zeile verglichen.

## Die App

Doppelklick auf `gira-mcp.exe` (oder `python -m gira_mcp.app [config.toml]`) startet die App: ein Tray-Symbol (Haus mit Ampel: grün =
verbunden, gelb = pausiert, rot = Fehler) und ein Fenster (Edge im App-Modus, Oberfläche unter `http://127.0.0.1:8765`). Ein zweiter
Doppelklick öffnet nur das Fenster der laufenden App. Startet Claude dieselbe EXE (mit Pipe auf stdin und Konfigurationspfad), läuft sie
als MCP-Server.

| Seite | Inhalt |
|---|---|
| Übersicht | Verbindung zum X1, laufende Claude-Verbindungen (Client, seit wann, Aufrufe), Schalter **MCP aktiv** und **Schreiben erlaubt**, letzte Aufrufe |
| Rechte | jede Funktion *verborgen / lesen / schreiben*, aufklappbar mit Live-Werten und Schreibfreigabe pro Datenpunkt; Suche, Filter |
| Protokoll | alle Aufrufe (Zeit, Client, Tool, Argumente, Ergebnis, Dauer), Filter Schreiben/Fehler, CSV-Export |
| Diagnose | alle Datenpunkte lesen; zeigt, welche keinen Status liefern, mit Hinweis zur Abhilfe |
| Einstellungen | IP, Benutzer, Passwort, Zertifikat (Fingerabdruck per Klick vom Gerät holen), **In Claude eintragen** (auch Store-Version), Autostart |

Tray-Menü: Öffnen, MCP aktiv, Schreiben erlaubt, Beenden. Alle Schalter wirken sofort, ohne Claude neu zu starten.
Ideen für weitere Ausbaustufen: [docs/APP-KONZEPT.md](docs/APP-KONZEPT.md).

## Windows (.exe)

`gira-mcp.exe` ist Server und App als einzelne Datei, ohne installiertes Python. Bauen muss man unter Windows (PyInstaller kann nicht von macOS/Linux aus
cross-kompilieren), entweder lokal oder über GitHub Actions:

```powershell
.\build_exe.ps1            # erzeugt dist\gira-mcp.exe
```
Oder Workflow [windows-exe.yml](.github/workflows/windows-exe.yml) laufen lassen und `gira-mcp-windows` als Artefakt herunterladen.

Einrichtung: `gira-mcp.exe` und `config.toml` (aus `config.example.toml`) in einen Ordner legen, z. B. `C:\Gira\`. Ohne Argument wird `config.toml` neben der EXE gelesen.
Zertifikat holen (statt `openssl`): im Browser `https://<X1-IP>` öffnen und das Zertifikat als PEM exportieren, oder den SHA-256-Fingerabdruck dort ablesen und `fingerprint_sha256` setzen.

Claude Desktop (`%APPDATA%\Claude\claude_desktop_config.json`):
```json
{ "mcpServers": { "gira-x1": { "command": "C:\\Gira\\gira-mcp.exe", "args": ["C:\\Gira\\config.toml"] } } }
```
Bei der Store-Version von Claude Desktop liegt die Datei stattdessen unter
`%LOCALAPPDATA%\Claude-Data\claude_pzs8sxrjxfjjc\claude_desktop_config.json` (am sichersten: Einstellungen → Entwickler → Konfiguration bearbeiten).
Einfacher: in der App unter Einstellungen „In Claude eintragen“. Nach einem Austausch der EXE Claude komplett beenden (Tray-Symbol → Beenden)
und neu starten; Änderungen an `config.toml` wirken dagegen sofort.
`config.toml` als UTF-8 **ohne BOM** speichern (Windows-Editor tut das; `Set-Content -Encoding utf8` in PowerShell 5.1 nicht).

**Status:** Unter Windows 11 gebaut und gegen einen echten X1 (Firmware 3.0.52, API v3) getestet: Anmeldung (auch mit Fingerabdruck),
Funktionsliste, Lesen einzelner und vieler Werte, Diagnose, App-Oberfläche, Tray-Start, stdio-Betrieb der Fenster-EXE. Schreiben ist nur gegen
den Simulator getestet. Die Tests (`pytest`) laufen unter Windows und macOS/Linux; der macOS-Installer und das Menüleisten-Symbol unter macOS sind noch nicht auf einem echten Mac erprobt (Paketinstallation, App-Oberfläche und Server-Start aus dem installierten Paket sind unter Windows geprüft).

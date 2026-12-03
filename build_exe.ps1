# Baut dist\gira-mcp.exe (eine Datei, zwei Rollen: MCP-Server für Claude und App mit Tray-Symbol).
# Muss unter Windows laufen (PyInstaller kann nicht cross-kompilieren). Voraussetzung: Python 3.11+ (py -3.12).
# Das virtuelle Environment liegt bewusst auf der lokalen Platte (auf Netzlaufwerken geht beim Installieren leicht etwas kaputt).
param([string]$Venv = "$env:LOCALAPPDATA\gira-mcp-build\venv")
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$work = Split-Path $Venv
if (-not (Test-Path "$Venv\Scripts\python.exe")) { py -3.12 -m venv $Venv }
& "$Venv\Scripts\python" -m pip install -q -e "$root[test,app]" "mcp[cli]>=2,<3" pyinstaller
& "$Venv\Scripts\python" -c "from gira_mcp.app import _icon_image; _icon_image('#2fb36d').save(r'$work\gira-mcp.ico', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64)])"
& "$Venv\Scripts\pyinstaller" --noconfirm --onefile --windowed --name gira-mcp --icon "$work\gira-mcp.ico" `
    --collect-all mcp --collect-all mcp_types --hidden-import pystray._win32 `
    --add-data "$root\gira_mcp\ui.html;gira_mcp" `
    --workpath "$work\work" --specpath $work --distpath "$root\dist" "$root\gira_exe.py"
& "$Venv\Scripts\python" "$root\tests\smoke_exe.py" "$root\dist\gira-mcp.exe"
Write-Host "Fertig: dist\gira-mcp.exe  (config.toml daneben legen; Doppelklick öffnet die App)"

# Baut dist\gira-mcp.exe (einzelne Datei). Muss unter Windows laufen (PyInstaller kann nicht cross-kompilieren).
# Voraussetzung: Python 3.11+ (py -3.12)
$ErrorActionPreference = "Stop"
py -3.12 -m venv .build-venv
.\.build-venv\Scripts\python -m pip install -q -e . "mcp[cli]>=2,<3" pyinstaller
.\.build-venv\Scripts\pyinstaller --onefile --name gira-mcp --collect-all mcp --collect-all mcp_types gira_exe.py
Write-Host "Fertig: dist\gira-mcp.exe  (config.toml daneben legen)"

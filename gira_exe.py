"""Einstieg der Windows-EXE und der macOS-App: eine Datei, zwei Rollen.

- Von Claude gestartet (stdin ist eine Pipe, Pfad zur config.toml als Argument) → MCP-Server über stdio.
- Doppelklick (kein stdin bzw. Konsole) oder --app → Gira-MCP-App mit Tray-Symbol und Fenster.
- macOS: Server nur mit --server (aus dem Finder ist stdin /dev/null, daran lässt sich die Rolle nicht erkennen).
"""
import sys


def _is_app_start(argv: list[str]) -> bool:
    if "--app" in argv:
        return True
    if "--server" in argv:
        return False
    if sys.platform == "darwin":
        return True
    stdin = sys.stdin
    if stdin is None:  # GUI-EXE per Doppelklick: kein stdin
        return True
    try:
        return stdin.isatty() and not argv
    except (ValueError, OSError):
        return True


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("-psn_")]  # alte macOS-Versionen hängen das beim Start an
    if _is_app_start(args):
        from gira_mcp.app import main as app_main
        app_main([a for a in args if a != "--app"])
    else:
        sys.argv = [sys.argv[0]] + [a for a in args if a != "--server"]
        from gira_mcp.server import main as server_main
        server_main()

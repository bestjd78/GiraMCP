"""Einstieg der Windows-EXE: eine Datei, zwei Rollen.

- Von Claude gestartet (stdin ist eine Pipe, Pfad zur config.toml als Argument) → MCP-Server über stdio.
- Doppelklick (kein stdin bzw. Konsole) oder --app → Gira-MCP-App mit Tray-Symbol und Fenster.
"""
import sys


def _is_app_start(argv: list[str]) -> bool:
    if "--app" in argv:
        return True
    if "--server" in argv:
        return False
    stdin = sys.stdin
    if stdin is None:  # GUI-EXE per Doppelklick: kein stdin
        return True
    try:
        return stdin.isatty() and not argv
    except (ValueError, OSError):
        return True


if __name__ == "__main__":
    args = sys.argv[1:]
    if _is_app_start(args):
        from gira_mcp.app import main as app_main
        app_main([a for a in args if a != "--app"])
    else:
        sys.argv = [sys.argv[0]] + [a for a in args if a != "--server"]
        from gira_mcp.server import main as server_main
        server_main()

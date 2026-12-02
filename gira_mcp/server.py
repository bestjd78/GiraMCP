"""MCP-Server (stdio) für den Gira X1. Standard: nur lesen; Schreibtool nur bei expliziter Freigabe."""
from __future__ import annotations

import functools
import logging
import sys
from contextlib import asynccontextmanager
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .client import GiraClient, GiraError, scrub
from .config import ConfigError, load_config
from .values import coerce


class _Redact(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg, record.args = scrub(record.getMessage()), None
        return True


def setup_logging() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)  # stdout gehört dem MCP-Protokoll
    for h in logging.getLogger().handlers:
        h.addFilter(_Redact())
    for noisy in ("httpx", "httpcore"):  # httpx loggt sonst komplette URLs inkl. ?token= (v2)
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _guard(fn):
    """Fehler als MCP-Tool-Fehler melden; Geheimnisse werden nie ausgegeben."""
    @functools.wraps(fn)
    async def wrapper(*a, **kw):
        try:
            return await fn(*a, **kw)
        except ToolError:
            raise
        except (GiraError, ValueError) as e:
            raise ToolError(scrub(str(e))) from None
        except Exception as e:  # noqa: BLE001
            raise ToolError(f"Interner Fehler ({type(e).__name__})") from None
    return wrapper


def build_server(cfg, client: GiraClient | None = None) -> MCPServer:
    gira = client or GiraClient(cfg)

    @asynccontextmanager
    async def lifespan(_):
        yield
        await gira.aclose()

    mcp = MCPServer(
        "gira-x1", lifespan=lifespan,
        instructions="Gira X1: Räume, Funktionen und Datenpunkte abfragen. Schreiben nur, wenn gira_write_value angeboten wird "
                     "und die UID vom Betreiber freigegeben wurde.")

    def ops(d: dict) -> list[str]:
        return [n for f, n in (("canRead", "read"), ("canWrite", "write"), ("canEvent", "event")) if d.get(f)]

    def find_dp(ui: dict, uid: str):
        gira.check_uid(uid)
        if uid not in ui["datapoints"]:
            raise ValueError(f"Datenpunkt {uid} existiert im Gira-Projekt nicht (Funktions-UIDs: gira_get_datapoints nutzen)")
        return ui["datapoints"][uid]

    @mcp.tool()
    @_guard
    async def gira_status() -> dict[str, Any]:
        """Erreichbarkeit, Firmware und verwendete API-Version (v3 bevorzugt, v2 Fallback) des Gira X1."""
        return await gira.status()

    @mcp.tool()
    @_guard
    async def gira_list_functions(room: str | None = None) -> dict[str, Any]:
        """Listet Funktionen mit Raum, Typ und UID. `room` filtert (Teilstring, ohne Groß-/Kleinschreibung) nach Raum bzw. Gebäudeteil."""
        ui = await gira.ui()
        out = []
        for f in ui["functions"].values():
            path = " / ".join(f["room_path"])
            if room and room.casefold() not in path.casefold():
                continue
            out.append({"uid": f["uid"], "name": f.get("displayName"), "room": path or None,
                        "functionType": f.get("functionType"), "channelType": f.get("channelType")})
        return {"count": len(out), "functions": out}

    @mcp.tool()
    @_guard
    async def gira_get_datapoints(function_uid: str) -> dict[str, Any]:
        """Datenpunkte einer Funktion: UID, Name, Datentyp (aus der Kanaldefinition, falls bekannt) und Operationen (read/write/event)."""
        ui = await gira.ui()
        f = ui["functions"].get(gira.check_uid(function_uid))
        if not f:
            raise ValueError(f"Funktion {function_uid} nicht gefunden")
        dps = [{"uid": d["uid"], "name": d["name"], "type": d["type"], "operations": ops(d),
                "write_enabled": gira_write_enabled(d["uid"], d)} for d in f.get("dataPoints", [])]
        return {"function": {"uid": f["uid"], "name": f.get("displayName"), "room": " / ".join(f["room_path"]) or None,
                             "channelType": f.get("channelType")}, "datapoints": dps}

    def gira_write_enabled(uid: str, d: dict) -> bool:
        return cfg.write_enabled and uid in cfg.write_uids and bool(d.get("canWrite"))

    @mcp.tool()
    @_guard
    async def gira_read_value(uid: str) -> dict[str, Any]:
        """Liest den aktuellen Wert eines lesbaren Datenpunkts (UID aus gira_get_datapoints). Werte kommen als Text."""
        f, d = find_dp(await gira.ui(), uid)
        if not d.get("canRead"):
            raise ValueError(f"Datenpunkt {uid} ({d['name']}) ist nicht lesbar")
        return {"uid": uid, "name": d["name"], "type": d["type"], "function": f.get("displayName"),
                "value": await gira.get_value(uid)}

    if cfg.write_enabled and cfg.write_uids:
        @mcp.tool()
        @_guard
        async def gira_write_value(uid: str, value: str | int | float | bool) -> dict[str, Any]:
            """Schreibt einen Wert an einen vom Betreiber freigegebenen, schreibbaren Datenpunkt. Typ und Wertebereich werden geprüft (Bool/Switch: 0/1, Percent: 0-100, Byte: 0-255)."""
            gira.check_uid(uid)
            if uid not in cfg.write_uids:
                raise ValueError(f"Datenpunkt {uid} ist nicht für Schreibzugriffe freigegeben")
            f, d = find_dp(await gira.ui(), uid)
            if not d.get("canWrite"):
                raise ValueError(f"Datenpunkt {uid} ({d['name']}) ist laut Gira-API nicht schreibbar")
            v = coerce(d["type"], value)
            await gira.set_value(uid, v)
            return {"ok": True, "uid": uid, "name": d["name"], "function": f.get("displayName"), "written": v}

    return mcp


def main() -> None:
    setup_logging()
    try:
        cfg = load_config(sys.argv[1] if len(sys.argv) > 1 else None)
    except ConfigError as e:
        sys.exit(f"Konfigurationsfehler: {e}")
    logging.info("Gira-MCP startet (Schreiben: %s)", f"{len(cfg.write_uids)} UIDs freigegeben" if cfg.write_enabled else "aus")
    build_server(cfg).run("stdio")

"""MCP-Server (stdio) für den Gira X1. Standard: nur lesen; Schreibtools nur bei expliziter Freigabe."""
from __future__ import annotations

import asyncio
import functools
import logging
import sys
from contextlib import asynccontextmanager
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .client import GiraClient, GiraError, scrub
from .config import UID_RE, ConfigError, load_config
from .values import coerce

# Einheiten: zuerst aus dem Datentyp, sonst (bei Float/Integer ohne Einheit) aus Schlüsselwörtern im Funktionsnamen.
UNIT_BY_TYPE = {"Temperature": "°C", "Percent": "%", "Lux": "lx"}
UNIT_BY_KEYWORD = (("co2", "ppm"), ("luftfeuchte", "%"), ("feuchtigkeit", "%"), ("humidity", "%"),
                   ("temperatur", "°C"), ("windgeschwind", "m/s"), ("wind", "m/s"))
ON_OFF_TYPES = {"Switch", "Bool"}
MAX_READ_FUNCTIONS = 100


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


# ---------- Darstellung ----------
def room_of(f: dict) -> str | None:
    return " / ".join(f.get("room_path") or []) or None


def unit_for(f: dict, d: dict) -> str | None:
    """Einheit, abgeleitet aus dem Datentyp bzw. dem Funktionsnamen (die API selbst liefert keine Einheiten)."""
    t = d.get("type")
    if t in UNIT_BY_TYPE:
        return UNIT_BY_TYPE[t]
    if t in (None, "Float", "Integer"):
        name = (f.get("displayName") or "").casefold()
        return next((u for kw, u in UNIT_BY_KEYWORD if kw in name), None)
    return None


def label_for(f: dict, d: dict) -> str:
    """Sprechender Name: bei Funktionen mit einem Datenpunkt der Funktionsname, sonst 'Funktion – Datenpunkt'."""
    fname = f.get("displayName") or f.get("uid")
    return fname if len(f.get("dataPoints") or []) <= 1 else f"{fname} – {d.get('name')}"


def _number(raw: Any) -> int | float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        x = float(raw)
    except (TypeError, ValueError):
        return None
    if x != x or x in (float("inf"), float("-inf")):
        return None
    return int(x) if x.is_integer() else x


def present(f: dict, d: dict, raw: Any) -> dict[str, Any]:
    """Wert mit Zahl, Einheit und lesbarer Anzeige (z. B. '1792 ppm', 'ein')."""
    num, unit = _number(raw), unit_for(f, d)
    if d.get("type") in ON_OFF_TYPES and num in (0, 1):
        display = "ein" if num else "aus"
    elif num is not None:
        text = str(num) if isinstance(num, int) else f"{num:.2f}".rstrip("0").rstrip(".")
        display = f"{text} {unit}" if unit else text
    else:
        display = raw if raw not in ("", None) else None  # leer = vom Gerät (noch) kein Wert
    return {"value": raw, "number": num, "unit": unit, "display": display}


def build_server(cfg, client: GiraClient | None = None) -> MCPServer:
    gira = client or GiraClient(cfg)

    @asynccontextmanager
    async def lifespan(_):
        yield
        await gira.aclose()

    mcp = MCPServer(
        "gira-x1", lifespan=lifespan,
        instructions="Gira X1: Räume, Funktionen und Datenpunkte abfragen. Für mehrere Werte auf einmal (z. B. alle CO2- oder "
                     "Feuchtewerte, alles in einem Raum) gira_read_values nutzen. Schreiben nur, wenn gira_set bzw. "
                     "gira_write_value angeboten wird und der Datenpunkt vom Betreiber freigegeben wurde.")

    def ops(d: dict) -> list[str]:
        return [n for f, n in (("canRead", "read"), ("canWrite", "write"), ("canEvent", "event")) if d.get(f)]

    def find_dp(ui: dict, uid: str):
        gira.check_uid(uid)
        if uid not in ui["datapoints"]:
            raise ValueError(f"Datenpunkt {uid} existiert im Gira-Projekt nicht (Funktions-UIDs: gira_get_datapoints nutzen)")
        return ui["datapoints"][uid]

    def write_enabled(uid: str, d: dict) -> bool:
        return cfg.write_enabled and uid in cfg.write_uids and bool(d.get("canWrite"))

    def matches(f: dict, query: str | None, room: str | None) -> bool:
        path = room_of(f) or ""
        if room and room.casefold() not in path.casefold():
            return False
        hay = f"{f.get('displayName') or ''} {path}".casefold()
        return all(w in hay for w in (query or "").casefold().split())

    def select(ui: dict, query: str | None, room: str | None, uids: list[str] | None) -> list[dict]:
        if uids:
            missing = [u for u in uids if gira.check_uid(u) not in ui["functions"]]
            if missing:
                raise ValueError(f"Funktion(en) nicht gefunden: {missing}")
            pool = [ui["functions"][u] for u in dict.fromkeys(uids)]
        else:
            pool = list(ui["functions"].values())
        return [f for f in pool if matches(f, query, room)]

    def resolve_function(ui: dict, ref: str) -> dict:
        """Funktion per UID, exaktem Namen oder eindeutiger Wortsuche in Name + Raum."""
        ref = (ref or "").strip()
        if UID_RE.match(ref) and ref in ui["functions"]:
            return ui["functions"][ref]
        funcs = list(ui["functions"].values())
        for cands in ([f for f in funcs if (f.get("displayName") or "").casefold() == ref.casefold()],
                      [f for f in funcs if matches(f, ref, None)]):
            if len(cands) == 1:
                return cands[0]
            if len(cands) > 1:
                shown = ", ".join(f"{f.get('displayName')} [{room_of(f) or '-'}] ({f['uid']})" for f in cands[:10])
                raise ValueError(f"'{ref}' ist mehrdeutig: {shown}{' …' if len(cands) > 10 else ''}. UID oder Raum mit angeben.")
        raise ValueError(f"Keine Funktion passt zu '{ref}' (gira_list_functions mit query nutzen)")

    async def write(uid: str, value: Any) -> dict[str, Any]:
        gira.check_uid(uid)
        if uid not in cfg.write_uids:
            raise ValueError(f"Datenpunkt {uid} ist nicht für Schreibzugriffe freigegeben")
        f, d = find_dp(await gira.ui(), uid)
        if not d.get("canWrite"):
            raise ValueError(f"Datenpunkt {uid} ({d['name']}) ist laut Gira-API nicht schreibbar")
        v = coerce(d["type"], value)
        await gira.set_value(uid, v)
        return {"ok": True, "uid": uid, "name": d["name"], "label": label_for(f, d), "function": f.get("displayName"),
                "room": room_of(f), "written": v}

    @mcp.tool()
    @_guard
    async def gira_status() -> dict[str, Any]:
        """Erreichbarkeit, Firmware und verwendete API-Version (v3 bevorzugt, v2 Fallback) des Gira X1."""
        return await gira.status()

    @mcp.tool()
    @_guard
    async def gira_list_functions(room: str | None = None, query: str | None = None) -> dict[str, Any]:
        """Listet Funktionen mit Raum, Typ und UID. `room` filtert nach Raumpfad (Teilstring), `query` nach Wörtern, die alle
        im Funktionsnamen oder Raum vorkommen müssen (z. B. "jalousie wohnzimmer"). Groß-/Kleinschreibung egal."""
        ui = await gira.ui()
        out = [{"uid": f["uid"], "name": f.get("displayName"), "room": room_of(f),
                "functionType": f.get("functionType"), "channelType": f.get("channelType")}
               for f in ui["functions"].values() if matches(f, query, room)]
        return {"count": len(out), "functions": out}

    @mcp.tool()
    @_guard
    async def gira_get_datapoints(function_uid: str) -> dict[str, Any]:
        """Datenpunkte einer Funktion: UID, Name, sprechender Name, Datentyp (aus der Kanaldefinition, falls bekannt), Einheit
        (abgeleitet) und Operationen (read/write/event)."""
        ui = await gira.ui()
        f = ui["functions"].get(gira.check_uid(function_uid))
        if not f:
            raise ValueError(f"Funktion {function_uid} nicht gefunden")
        dps = [{"uid": d["uid"], "name": d["name"], "label": label_for(f, d), "type": d["type"], "unit": unit_for(f, d),
                "operations": ops(d), "write_enabled": write_enabled(d["uid"], d)} for d in f.get("dataPoints", [])]
        return {"function": {"uid": f["uid"], "name": f.get("displayName"), "room": room_of(f),
                             "channelType": f.get("channelType")}, "datapoints": dps}

    @mcp.tool()
    @_guard
    async def gira_read_value(uid: str) -> dict[str, Any]:
        """Liest den aktuellen Wert eines lesbaren Datenpunkts (UID aus gira_get_datapoints) mit Einheit und lesbarer Anzeige."""
        f, d = find_dp(await gira.ui(), uid)
        if not d.get("canRead"):
            raise ValueError(f"Datenpunkt {uid} ({d['name']}) ist nicht lesbar")
        return {"uid": uid, "name": d["name"], "label": label_for(f, d), "type": d["type"], "function": f.get("displayName"),
                "room": room_of(f), **present(f, d, await gira.get_value(uid))}

    @mcp.tool()
    @_guard
    async def gira_read_values(query: str | None = None, room: str | None = None,
                               function_uids: list[str] | None = None, limit: int = 40) -> dict[str, Any]:
        """Liest viele Werte auf einmal, z. B. query="co2", query="feuchte", room="Küche" oder query="heizung".
        Auswahl über `query` (alle Wörter müssen im Funktionsnamen oder Raum vorkommen), `room` (Teilstring im Raumpfad)
        und/oder `function_uids`; mehrere Angaben werden kombiniert. Liefert pro lesbarem Datenpunkt sprechenden Namen, Raum,
        Wert, Zahl, Einheit (aus Typ bzw. Funktionsname abgeleitet) und Anzeige. Funktionen, die denselben Datenpunkt
        nutzen, werden zusammengefasst (`also`). `limit` (max. 100) begrenzt die Zahl der Funktionen."""
        if not (query or room or function_uids):
            raise ValueError("query, room oder function_uids angeben (alle Werte auf einmal sind zu viel)")
        limit = max(1, min(int(limit), MAX_READ_FUNCTIONS))
        ui = await gira.ui()
        funcs = [f for f in select(ui, query, room, function_uids) if any(d.get("canRead") for d in f.get("dataPoints", []))]
        if len(funcs) > limit:
            raise ValueError(f"{len(funcs)} Funktionen passen, limit ist {limit}: Auswahl eingrenzen oder limit erhöhen")

        sem = asyncio.Semaphore(4)

        async def fetch(f: dict) -> dict[str, Any]:
            readable = [d["uid"] for d in f.get("dataPoints", []) if d.get("canRead")]
            async with sem:
                try:
                    got = await gira.get_values(f["uid"])
                    if all(u in got for u in readable):
                        return got
                except GiraError:
                    pass  # Fallback: einzeln lesen
                out: dict[str, Any] = {}
                for u in readable:
                    try:
                        out[u] = await gira.get_value(u)
                    except GiraError as e:
                        out[u] = e
                return out

        results = await asyncio.gather(*(fetch(f) for f in funcs))
        rows: dict[str, dict] = {}
        for f, got in zip(funcs, results):
            for d in f.get("dataPoints", []):
                if not d.get("canRead"):
                    continue
                if d["uid"] in rows:  # gleicher Datenpunkt in mehreren Funktionen bzw. unter mehreren Namen
                    row = rows[d["uid"]]
                    alias = (f"{d['name']} (gleicher Datenpunkt)" if row["function_uid"] == f["uid"]
                             else f"{f.get('displayName')} ({f['uid']})")
                    row.setdefault("also", []).append(alias)
                    continue
                row = {"label": label_for(f, d), "room": room_of(f), "uid": d["uid"], "function_uid": f["uid"],
                       "name": d["name"], "type": d["type"]}
                raw = got.get(d["uid"])
                if isinstance(raw, GiraError):
                    row["error"] = scrub(str(raw))
                else:
                    row.update(present(f, d, raw))
                rows[d["uid"]] = row
        return {"count": len(rows), "values": list(rows.values())}

    if cfg.write_enabled and cfg.write_uids:
        @mcp.tool()
        @_guard
        async def gira_write_value(uid: str, value: str | int | float | bool) -> dict[str, Any]:
            """Schreibt einen Wert an einen vom Betreiber freigegebenen, schreibbaren Datenpunkt. Typ und Wertebereich werden geprüft (Bool/Switch: 0/1, Percent: 0-100, Byte: 0-255)."""
            return await write(uid, value)

        @mcp.tool()
        @_guard
        async def gira_set(function: str, value: str | int | float | bool, datapoint: str | None = None) -> dict[str, Any]:
            """Schreibt per Funktionsname statt UID, z. B. function="Licht Küche Decke", datapoint="Brightness", value=40, oder
            function="Terrasse Beleuchtung 1", value="ein". `function`: UID, exakter Name oder eindeutige Wörter aus Name und
            Raum. `datapoint`: Name des Datenpunkts (OnOff, Brightness, Position, Set-Point, …); ohne Angabe wird der einzige
            freigegebene schreibbare Datenpunkt genommen. Es gelten dieselben Regeln wie bei gira_write_value (nur freigegebene
            Datenpunkte, Typ-/Bereichsprüfung)."""
            f = resolve_function(await gira.ui(), function)
            dps = f.get("dataPoints", [])
            if datapoint:
                d = next((d for d in dps if d["name"].casefold() == datapoint.strip().casefold()), None)
                if d is None:
                    raise ValueError(f"'{f.get('displayName')}' hat keinen Datenpunkt '{datapoint}' (vorhanden: "
                                     f"{', '.join(x['name'] for x in dps)})")
            else:
                allowed = [d for d in dps if write_enabled(d["uid"], d)]
                if len(allowed) != 1:
                    names = ", ".join(f"{d['name']} ({d['uid']}{', freigegeben' if write_enabled(d['uid'], d) else ''})"
                                      for d in dps if d.get("canWrite"))
                    why = "keiner" if not allowed else "mehrere"
                    raise ValueError(f"Bei '{f.get('displayName')}' sind {why} der schreibbaren Datenpunkte freigegeben – "
                                     f"datapoint angeben. Schreibbar: {names or 'keine'}")
                d = allowed[0]
            return await write(d["uid"], value)

    return mcp


def main() -> None:
    setup_logging()
    try:
        cfg = load_config(sys.argv[1] if len(sys.argv) > 1 else None)
    except ConfigError as e:
        sys.exit(f"Konfigurationsfehler: {e}")
    logging.info("Gira-MCP startet (Schreiben: %s)", f"{len(cfg.write_uids)} UIDs freigegeben" if cfg.write_enabled else "aus")
    build_server(cfg).run("stdio")

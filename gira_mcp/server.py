"""MCP-Server (stdio) für den Gira X1. Standard: nur lesen; Schreiben nur für freigegebene Datenpunkte.

Die Konfiguration wird bei jedem Tool-Aufruf neu gelesen, wenn sich die Datei geändert hat (Hauptschalter, Rechte,
Verbindung) – ein Neustart von Claude ist dafür nicht nötig. Jeder Aufruf landet im Aktivitätsprotokoll der App.
"""
from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError

from .client import GiraApiError, GiraClient, GiraError, scrub
from .config import UID_RE, Config, ConfigError, config_path, load_config
from .runtime import Heartbeat, LiveConfig, log_activity, summarize
from .values import coerce

# Einheiten: zuerst aus dem Datentyp, sonst (bei Float/Integer ohne Einheit) aus Schlüsselwörtern im Funktionsnamen.
UNIT_BY_TYPE = {"Temperature": "°C", "Percent": "%", "Lux": "lx"}
UNIT_BY_KEYWORD = (("co2", "ppm"), ("luftfeuchte", "%"), ("feuchtigkeit", "%"), ("humidity", "%"),
                   ("temperatur", "°C"), ("windgeschwind", "m/s"), ("wind", "m/s"))
ON_OFF_TYPES = {"Switch", "Bool"}
COMMAND_TYPES = {"Trigger", "Scene", "Percentage"}  # reine Befehle, haben nie einen Status
TEXT_TYPES = {"String", "Uri"}
MAX_READ_FUNCTIONS = 100
HINT_NO_STATUS = ("Der X1 hat seit seinem Start keinen Wert für diesen Datenpunkt bekommen. Die API kann keinen Wert vom Bus "
                  "anfordern. Abhilfe im Projekt: in der ETS am Status-Objekt das L-Flag setzen und im GPA am Datenpunkt "
                  "die Initialisierung ‚vom Bus lesen‘ wählen; danach liefert er nach dem nächsten X1-Start einen Wert.")
PAUSED = "Gira MCP ist pausiert. In der Gira-MCP-App (Tray-Symbol) wieder einschalten."
WRITE_OFF = "Schreiben ist ausgeschaltet. In der Gira-MCP-App unter ‚Rechte‘ einschalten und Datenpunkte freigeben."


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


def is_command(d: dict) -> bool:
    """Reiner Befehl ohne Status: laut Kanaltabelle nicht lesbar oder ein Befehlstyp."""
    ops = d.get("doc_ops")
    return d.get("type") in COMMAND_TYPES or (isinstance(ops, str) and "R" not in ops)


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
    """Wert mit Zahl, Einheit, lesbarer Anzeige (z. B. '1792 ppm', 'ein') und Status (ok/command_only/no_status_yet)."""
    num, unit = _number(raw), unit_for(f, d)
    if raw == "" and d.get("type") in TEXT_TYPES:  # leerer Text ist ein gültiger Wert (z. B. Sonos ohne Wiedergabe)
        return {"value": raw, "number": None, "unit": None, "display": "(leer)", "status": "ok"}
    if raw in ("", None):
        st = "command_only" if is_command(d) else "no_status_yet"
        return {"value": raw, "number": None, "unit": unit, "display": None, "status": st}
    if d.get("type") in ON_OFF_TYPES and num in (0, 1):
        display = "ein" if num else "aus"
    elif num is not None:
        text = str(num) if isinstance(num, int) else f"{num:.2f}".rstrip("0").rstrip(".")
        display = f"{text} {unit}" if unit else text
    else:
        display = raw
    return {"value": raw, "number": num, "unit": unit, "display": display, "status": "ok"}


class _Static:
    """Feste Konfiguration (Tests, eingebettete Nutzung) mit derselben Schnittstelle wie LiveConfig."""

    def __init__(self, cfg: Config):
        self.cfg, self.error, self.path = cfg, None, None

    def refresh(self) -> bool:
        return False


def build_server(cfg: Config, client: GiraClient | None = None, *, live: LiveConfig | None = None,
                 base: Path | None = None) -> MCPServer:
    """`live`: Konfiguration mit automatischem Neuladen; `base`: Ordner für Aktivitätsprotokoll und Anmeldung bei der App."""
    conf = live or _Static(cfg)
    state = {"gira": client or GiraClient(conf.cfg), "key": conf.cfg.connection_key(), "own": client is None}
    beat = Heartbeat(base) if base else None

    def C() -> Config:
        return conf.cfg

    async def gira_now() -> GiraClient:
        """Aktueller Client; bei geänderten Verbindungsdaten wird neu verbunden."""
        if conf.refresh() and state["own"] and conf.cfg.connection_key() != state["key"]:
            old = state["gira"]
            state["gira"], state["key"] = GiraClient(conf.cfg), conf.cfg.connection_key()
            await old.aclose()
        return state["gira"]

    @asynccontextmanager
    async def lifespan(_):
        if beat:
            beat.touch()
        try:
            yield
        finally:
            if beat:
                beat.remove()
            if state["own"]:  # einen von außen übergebenen Client (App) nicht schließen
                await state["gira"].aclose()

    mcp = MCPServer(
        "gira-x1", lifespan=lifespan,
        instructions="Gira X1: Räume, Funktionen und Datenpunkte abfragen. Für mehrere Werte auf einmal (z. B. alle CO2- oder "
                     "Feuchtewerte, alles in einem Raum) gira_read_values nutzen. Leere Werte: status zeigt, ob es ein Befehl "
                     "ohne Status ist oder der X1 noch keinen Wert hat (gira_diagnose). Schreiben (gira_set, gira_write_value) "
                     "geht nur, wenn der Betreiber es in der Gira-MCP-App freigegeben hat.")

    def client_name(ctx: Any) -> str | None:
        try:
            info = ctx.session.client_params.client_info
            return f"{info.name} {info.version}".strip() if info else None
        except Exception:  # noqa: BLE001
            return None

    def tool(fn):
        """MCP-Tool mit Fehlerbehandlung, Hauptschalter, Neuladen der Konfiguration und Protokoll."""
        sig = inspect.signature(fn, eval_str=True)

        @functools.wraps(fn)
        async def wrapper(*a, **kw):
            ctx = kw.pop("ctx", None)
            t0, ok, result_note = time.perf_counter(), False, None
            try:
                await gira_now()
                if not C().mcp_enabled and fn.__name__ != "gira_status":
                    raise ToolError(PAUSED)
                res = await fn(*a, **kw)
                ok = True
                result_note = _note(res)
                return res
            except ToolError as e:
                result_note = str(e)
                raise
            except (GiraError, ValueError) as e:
                result_note = scrub(str(e))
                raise ToolError(result_note) from None
            except Exception as e:  # noqa: BLE001
                result_note = f"Interner Fehler ({type(e).__name__})"
                raise ToolError(result_note) from None
            finally:
                name = client_name(ctx)
                if beat:
                    beat.touch(name, called=True)
                if base:
                    log_activity(base, {"client": name, "tool": fn.__name__, "args": summarize(kw), "ok": ok,
                                        "write": fn.__name__ in ("gira_set", "gira_write_value"),
                                        "result": (result_note or "")[:300],
                                        "ms": round((time.perf_counter() - t0) * 1000)})

        params = list(sig.parameters.values()) + [
            inspect.Parameter("ctx", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=Context | None)]
        wrapper.__signature__ = sig.replace(parameters=params)
        wrapper.__annotations__ = {**{p.name: p.annotation for p in params}, "return": sig.return_annotation}
        return mcp.tool()(wrapper)

    def _note(res: Any) -> str:
        if isinstance(res, dict):
            if "written" in res:
                return f"{res.get('label')} = {res['written']}"
            if "count" in res:
                return f"{res['count']} Einträge"
            if "display" in res:
                return f"{res.get('label')}: {res.get('display') or res.get('status')}"
            if "authenticated" in res:
                return "angemeldet" if res["authenticated"] else (res.get("error") or {}).get("message", "nicht angemeldet")
        return ""

    # ---------- Sichtbarkeit ----------
    def view(ui: dict) -> tuple[dict, dict]:
        """Für Claude sichtbare Funktionen und Datenpunkte (ohne verborgene Funktionen)."""
        hidden = C().hidden_functions
        funcs = {u: f for u, f in ui["functions"].items() if u not in hidden}
        dps = {}
        for f in funcs.values():
            for d in f.get("dataPoints", []):
                dps.setdefault(d["uid"], (f, d))
        return funcs, dps

    async def ui_view() -> tuple[dict, dict]:
        return view(await state["gira"].ui())

    def ops(d: dict) -> list[str]:
        return [n for f, n in (("canRead", "read"), ("canWrite", "write"), ("canEvent", "event")) if d.get(f)]

    def find_dp(dps: dict, uid: str):
        GiraClient.check_uid(uid)
        if uid not in dps:
            raise ValueError(f"Datenpunkt {uid} existiert im Gira-Projekt nicht (Funktions-UIDs: gira_get_datapoints nutzen)")
        return dps[uid]

    def write_enabled(uid: str, d: dict) -> bool:
        return C().write_enabled and uid in C().write_uids and bool(d.get("canWrite"))

    def matches(f: dict, query: str | None, room: str | None) -> bool:
        path = room_of(f) or ""
        if room and room.casefold() not in path.casefold():
            return False
        hay = f"{f.get('displayName') or ''} {path}".casefold()
        return all(w in hay for w in (query or "").casefold().split())

    def select(funcs: dict, query: str | None, room: str | None, uids: list[str] | None) -> list[dict]:
        if uids:
            missing = [u for u in uids if GiraClient.check_uid(u) not in funcs]
            if missing:
                raise ValueError(f"Funktion(en) nicht gefunden: {missing}")
            pool = [funcs[u] for u in dict.fromkeys(uids)]
        else:
            pool = list(funcs.values())
        return [f for f in pool if matches(f, query, room)]

    def resolve_function(funcs: dict, ref: str) -> dict:
        """Funktion per UID, exaktem Namen oder eindeutiger Wortsuche in Name + Raum."""
        ref = (ref or "").strip()
        if UID_RE.match(ref) and ref in funcs:
            return funcs[ref]
        allf = list(funcs.values())
        for cands in ([f for f in allf if (f.get("displayName") or "").casefold() == ref.casefold()],
                      [f for f in allf if matches(f, ref, None)]):
            if len(cands) == 1:
                return cands[0]
            if len(cands) > 1:
                shown = ", ".join(f"{f.get('displayName')} [{room_of(f) or '-'}] ({f['uid']})" for f in cands[:10])
                raise ValueError(f"'{ref}' ist mehrdeutig: {shown}{' …' if len(cands) > 10 else ''}. UID oder Raum mit angeben.")
        raise ValueError(f"Keine Funktion passt zu '{ref}' (gira_list_functions mit query nutzen)")

    async def read_rows(funcs: list[dict]) -> list[dict]:
        """Liest alle lesbaren Datenpunkte der Funktionen (eine Anfrage pro Funktion, sonst einzeln)."""
        gira, sem = state["gira"], asyncio.Semaphore(4)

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
                        out[u] = await get_one(gira, u)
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
        return list(rows.values())

    async def get_one(gira: GiraClient, uid: str) -> Any:
        """Einzelwert; der X1 (Firmware 3.0) antwortet bei Datenpunkten ohne Wert mit HTTP 500 "Get value failed"."""
        try:
            return await gira.get_value(uid)
        except GiraApiError as e:
            if e.status == 500:
                return None
            raise

    async def write(uid: str, value: Any) -> dict[str, Any]:
        GiraClient.check_uid(uid)
        if not C().write_enabled:
            raise ValueError(WRITE_OFF)
        if uid not in C().write_uids:
            raise ValueError(f"Datenpunkt {uid} ist nicht für Schreibzugriffe freigegeben (Gira-MCP-App → Rechte)")
        _, dps = await ui_view()
        f, d = find_dp(dps, uid)
        if not d.get("canWrite"):
            raise ValueError(f"Datenpunkt {uid} ({d['name']}) ist laut Gira-API nicht schreibbar")
        v = coerce(d["type"], value)
        await state["gira"].set_value(uid, v)
        return {"ok": True, "uid": uid, "name": d["name"], "label": label_for(f, d), "function": f.get("displayName"),
                "room": room_of(f), "written": v}

    # ---------- Tools ----------
    @tool
    async def gira_status() -> dict[str, Any]:
        """Erreichbarkeit, Firmware und verwendete API-Version (v3 bevorzugt, v2 Fallback) des Gira X1, dazu ob Gira MCP
        aktiv ist und ob Schreiben freigegeben ist."""
        out = await state["gira"].status()
        out.update(mcp_enabled=C().mcp_enabled, write_enabled=C().write_enabled and bool(C().write_uids),
                   writable_datapoints=len(C().write_uids) if C().write_enabled else 0)
        if conf.error:
            out["config_warning"] = conf.error
        return out

    @tool
    async def gira_list_functions(room: str | None = None, query: str | None = None) -> dict[str, Any]:
        """Listet Funktionen mit Raum, Typ und UID. `room` filtert nach Raumpfad (Teilstring), `query` nach Wörtern, die alle
        im Funktionsnamen oder Raum vorkommen müssen (z. B. "jalousie wohnzimmer"). Groß-/Kleinschreibung egal."""
        funcs, _ = await ui_view()
        out = [{"uid": f["uid"], "name": f.get("displayName"), "room": room_of(f),
                "functionType": f.get("functionType"), "channelType": f.get("channelType")}
               for f in funcs.values() if matches(f, query, room)]
        return {"count": len(out), "functions": out}

    @tool
    async def gira_get_datapoints(function_uid: str) -> dict[str, Any]:
        """Datenpunkte einer Funktion: UID, Name, sprechender Name, Datentyp (aus der Kanaldefinition, falls bekannt), Einheit
        (abgeleitet), Operationen (read/write/event), ob es ein reiner Befehl ist und ob Schreiben freigegeben ist."""
        funcs, _ = await ui_view()
        f = funcs.get(GiraClient.check_uid(function_uid))
        if not f:
            raise ValueError(f"Funktion {function_uid} nicht gefunden")
        dps = [{"uid": d["uid"], "name": d["name"], "label": label_for(f, d), "type": d["type"], "unit": unit_for(f, d),
                "operations": ops(d), "command_only": is_command(d), "write_enabled": write_enabled(d["uid"], d)}
               for d in f.get("dataPoints", [])]
        return {"function": {"uid": f["uid"], "name": f.get("displayName"), "room": room_of(f),
                             "channelType": f.get("channelType")}, "datapoints": dps}

    @tool
    async def gira_read_value(uid: str) -> dict[str, Any]:
        """Liest den aktuellen Wert eines lesbaren Datenpunkts (UID aus gira_get_datapoints) mit Einheit und lesbarer Anzeige.
        `status`: ok, command_only (Befehl ohne Status) oder no_status_yet (X1 hat noch keinen Wert, siehe `hint`)."""
        _, dps = await ui_view()
        f, d = find_dp(dps, uid)
        if not d.get("canRead"):
            raise ValueError(f"Datenpunkt {uid} ({d['name']}) ist nicht lesbar")
        out = {"uid": uid, "name": d["name"], "label": label_for(f, d), "type": d["type"], "function": f.get("displayName"),
               "room": room_of(f), **present(f, d, await get_one(state["gira"], uid))}
        if out["status"] == "no_status_yet":
            out["hint"] = HINT_NO_STATUS
        return out

    @tool
    async def gira_read_values(query: str | None = None, room: str | None = None,
                               function_uids: list[str] | None = None, limit: int = 40) -> dict[str, Any]:
        """Liest viele Werte auf einmal, z. B. query="co2", query="feuchte", room="Küche" oder query="heizung".
        Auswahl über `query` (alle Wörter müssen im Funktionsnamen oder Raum vorkommen), `room` (Teilstring im Raumpfad)
        und/oder `function_uids`; mehrere Angaben werden kombiniert. Liefert pro lesbarem Datenpunkt sprechenden Namen, Raum,
        Wert, Zahl, Einheit (aus Typ bzw. Funktionsname abgeleitet), Anzeige und Status (ok/command_only/no_status_yet).
        Funktionen, die denselben Datenpunkt nutzen, werden zusammengefasst (`also`). `limit` (max. 100) begrenzt die
        Zahl der Funktionen."""
        if not (query or room or function_uids):
            raise ValueError("query, room oder function_uids angeben (alle Werte auf einmal sind zu viel)")
        limit = max(1, min(int(limit), MAX_READ_FUNCTIONS))
        funcs, _ = await ui_view()
        sel = [f for f in select(funcs, query, room, function_uids) if any(d.get("canRead") for d in f.get("dataPoints", []))]
        if len(sel) > limit:
            raise ValueError(f"{len(sel)} Funktionen passen, limit ist {limit}: Auswahl eingrenzen oder limit erhöhen")
        rows = await read_rows(sel)
        out: dict[str, Any] = {"count": len(rows), "values": rows}
        if any(r.get("status") == "no_status_yet" for r in rows):
            out["hint_no_status_yet"] = HINT_NO_STATUS
        return out

    @tool
    async def gira_diagnose() -> dict[str, Any]:
        """Prüft alle sichtbaren Datenpunkte: welche liefern keinen Wert (no_status_yet, mit Hinweis zur Abhilfe im
        Projekt), wie viele sind reine Befehle, und welche Fehler traten auf."""
        funcs, _ = await ui_view()
        sel = [f for f in funcs.values() if any(d.get("canRead") for d in f.get("dataPoints", []))]
        rows = await read_rows(sel)
        missing = [{k: r.get(k) for k in ("label", "room", "uid", "function_uid", "type")}
                   for r in rows if r.get("status") == "no_status_yet"]
        errors = [{"label": r["label"], "uid": r["uid"], "error": r["error"]} for r in rows if "error" in r]
        return {"count": len(rows), "ok": sum(r.get("status") == "ok" for r in rows),
                "command_only": sum(r.get("status") == "command_only" for r in rows),
                "no_status_yet": missing, "errors": errors, "hint": HINT_NO_STATUS if missing else None}

    @tool
    async def gira_write_value(uid: str, value: str | int | float | bool) -> dict[str, Any]:
        """Schreibt einen Wert an einen vom Betreiber freigegebenen, schreibbaren Datenpunkt (nur wenn Schreiben in der
        Gira-MCP-App eingeschaltet ist). Typ und Wertebereich werden geprüft (Bool/Switch: 0/1, Percent: 0-100, Byte: 0-255)."""
        return await write(uid, value)

    @tool
    async def gira_set(function: str, value: str | int | float | bool, datapoint: str | None = None) -> dict[str, Any]:
        """Schreibt per Funktionsname statt UID, z. B. function="Licht Küche Decke", datapoint="Brightness", value=40, oder
        function="Terrasse Beleuchtung 1", value="ein". `function`: UID, exakter Name oder eindeutige Wörter aus Name und
        Raum. `datapoint`: Name des Datenpunkts (OnOff, Brightness, Position, Set-Point, …); ohne Angabe wird der einzige
        freigegebene schreibbare Datenpunkt genommen. Nur möglich, wenn der Betreiber Schreiben in der Gira-MCP-App
        eingeschaltet und den Datenpunkt freigegeben hat; Typ und Wertebereich werden geprüft."""
        if not C().write_enabled:
            raise ValueError(WRITE_OFF)
        funcs, _ = await ui_view()
        f = resolve_function(funcs, function)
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
    path = config_path(sys.argv[1] if len(sys.argv) > 1 else None)
    try:
        live = LiveConfig(path)
    except ConfigError as e:
        sys.exit(f"Konfigurationsfehler: {e}")
    cfg = live.cfg
    logging.info("Gira-MCP startet (MCP: %s, Schreiben: %s)", "an" if cfg.mcp_enabled else "pausiert",
                 f"{len(cfg.write_uids)} UIDs freigegeben" if cfg.write_enabled else "aus")
    build_server(cfg, live=live, base=path.parent).run("stdio")

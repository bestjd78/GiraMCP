"""Gira-MCP-App: Tray-Symbol und Oberfläche (lokale Webseite im Edge-App-Fenster) zum Verwalten des MCP-Servers.

Start:  gira-mcp.exe (Doppelklick)  bzw.  python -m gira_mcp.app [config.toml] [--no-tray] [--no-window] [--port N]

Die Oberfläche läuft auf http://127.0.0.1:<port>/ und ist nur mit einem zufälligen Token erreichbar (steht in der URL,
die die App selbst öffnet). Sie liest und schreibt dieselbe config.toml wie der MCP-Server; der Server übernimmt
Änderungen beim nächsten Tool-Aufruf ohne Neustart von Claude.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import dataclasses
import hashlib
import io
import json
import logging
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .client import GiraClient, GiraError, _fetch_der, scrub
from .config import UID_RE, ConfigError, config_path, from_raw, load_raw, save_raw
from .runtime import list_servers, pid_alive, read_activity
from .values import SUPPORTED

APP_FILE = "app.json"
SERVER_NAME = "gira-x1"
DEFAULT_PORT = 8765
log = logging.getLogger("gira_mcp.app")


def _exe_command() -> tuple[str, list[str]]:
    """Wie Claude den MCP-Server starten soll: die EXE bzw. der aktuelle Python-Interpreter mit -m gira_mcp."""
    if getattr(sys, "frozen", False):
        return sys.executable, ["--server"] if sys.platform == "darwin" else []
    return sys.executable, ["-m", "gira_mcp"]


def claude_config_files() -> list[Path]:
    """Mögliche claude_desktop_config.json: klassische Installation und Store-Version (Claude-Data\\<Paket>)."""
    out: list[Path] = []
    appdata, local = os.environ.get("APPDATA"), os.environ.get("LOCALAPPDATA")
    if appdata:
        out.append(Path(appdata) / "Claude" / "claude_desktop_config.json")
    if local:
        base = Path(local) / "Claude-Data"
        if base.is_dir():
            out += [d / "claude_desktop_config.json" for d in sorted(base.iterdir()) if d.is_dir()]
    if sys.platform == "darwin":
        out.append(Path.home() / "Library/Application Support/Claude/claude_desktop_config.json")
    # nur Orte, deren Ordner existiert (Claude ist dort installiert)
    return [p for p in out if p.parent.is_dir()]


class Backend:
    """Alles, was die Oberfläche braucht. Läuft in Threads; Gira-Aufrufe gehen über eine eigene asyncio-Schleife."""

    def __init__(self, path: str | os.PathLike | None):
        self.path = config_path(path)
        self.base = self.path.parent
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="gira-loop", daemon=True).start()
        self._client: GiraClient | None = None
        self._key: tuple | None = None
        self.last_status: dict[str, Any] | None = None
        self.last_status_ts: float | None = None
        self._lock = threading.RLock()

    # ---------- Konfiguration ----------
    def raw(self) -> dict[str, Any]:
        try:
            return load_raw(self.path)
        except ConfigError:
            if not self.path.exists():
                return {}
            raise

    def save(self, raw: dict[str, Any]) -> None:
        with self._lock:
            save_raw(raw, self.path)

    def cfg(self):
        return from_raw(self.raw(), self.path)

    def run(self, coro, timeout: float = 60):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    async def _gira(self) -> GiraClient:
        cfg = self.cfg()
        if self._client is None or cfg.connection_key() != self._key:
            if self._client:
                await self._client.aclose()
            self._client, self._key = GiraClient(cfg), cfg.connection_key()
        return self._client

    async def _call_tool(self, tool: str, args: dict | None = None) -> Any:
        """Ruft ein Tool des MCP-Servers in-process auf (gleiche Logik wie für Claude), ohne Sperren und Protokoll."""
        from mcp import Client

        from .server import build_server
        cfg = dataclasses.replace(self.cfg(), mcp_enabled=True, hidden_functions=frozenset())
        srv = build_server(cfg, client=await self._gira())
        async with Client(srv) as c:
            r = await c.call_tool(tool, args or {})
        if r.is_error:
            raise GiraError(r.content[0].text if r.content else "Fehler")
        return r.structured_content

    # ---------- Status ----------
    def check_status(self) -> dict[str, Any]:
        try:
            st = self.run((lambda: self._status())(), timeout=40)
        except ConfigError as e:
            st = {"reachable": False, "authenticated": False, "error": {"kind": "config", "message": str(e)}}
        self.last_status, self.last_status_ts = st, time.time()
        return st

    async def _status(self) -> dict[str, Any]:
        return await (await self._gira()).status()

    def overview(self) -> dict[str, Any]:
        raw = self.raw()
        mcp, wr, x1 = raw.get("mcp", {}), raw.get("write", {}), raw.get("x1", {})
        try:
            self.cfg()
            cfg_error = None
        except ConfigError as e:
            cfg_error = str(e)
        return {
            "config_path": str(self.path), "config_error": cfg_error,
            "mcp_enabled": bool(mcp.get("enabled", True)),
            "write_enabled": bool(wr.get("enabled", False)), "write_count": len(wr.get("datapoints", [])),
            "hidden_count": len(raw.get("access", {}).get("hidden", [])),
            "host": x1.get("host"), "status": self.last_status, "status_ts": self.last_status_ts,
            "servers": list_servers(self.base), "activity": read_activity(self.base, 12)[::-1],
            "claude": self.claude_state(), "autostart": autostart_enabled(),
        }

    # ---------- Schalter ----------
    def toggle(self, mcp: bool | None = None, write: bool | None = None) -> None:
        raw = self.raw()
        if mcp is not None:
            raw.setdefault("mcp", {})["enabled"] = bool(mcp)
        if write is not None:
            raw.setdefault("write", {})["enabled"] = bool(write)
            raw["write"].setdefault("datapoints", [])
        self.save(raw)

    # ---------- Rechte ----------
    def functions(self) -> dict[str, Any]:
        ui = self.run(self._ui())
        raw = self.raw()
        hidden = set(raw.get("access", {}).get("hidden", []))
        wuids = set(raw.get("write", {}).get("datapoints", []))
        out = []
        for f in ui["functions"].values():
            dps = []
            for d in f.get("dataPoints", []):
                writable = bool(d.get("canWrite")) and d.get("type") in SUPPORTED
                dps.append({"uid": d["uid"], "name": d["name"], "type": d.get("type"), "read": bool(d.get("canRead")),
                            "can_write": bool(d.get("canWrite")), "writable": writable, "write": d["uid"] in wuids})
            any_w = any(d["write"] for d in dps)
            mode = "hidden" if f["uid"] in hidden else ("write" if any_w else "read")
            out.append({"uid": f["uid"], "name": f.get("displayName"), "room": " / ".join(f.get("room_path") or []) or "",
                        "type": (f.get("functionType") or "").rsplit(".", 1)[-1], "mode": mode,
                        "writable": any(d["writable"] for d in dps), "datapoints": dps})
        out.sort(key=lambda x: (x["room"], x["name"] or ""))
        return {"functions": out, "write_enabled": bool(raw.get("write", {}).get("enabled", False))}

    async def _ui(self) -> dict:
        return await (await self._gira()).ui()

    def set_mode(self, function_uid: str, mode: str) -> None:
        if mode not in ("hidden", "read", "write") or not UID_RE.match(function_uid):
            raise ValueError("ungültige Angabe")
        ui = self.run(self._ui())
        f = ui["functions"].get(function_uid)
        if not f:
            raise ValueError(f"Funktion {function_uid} nicht gefunden")
        raw = self.raw()
        hidden = set(raw.setdefault("access", {}).get("hidden", []))
        wr = raw.setdefault("write", {})
        wuids = set(wr.get("datapoints", []))
        dps = f.get("dataPoints", [])
        if mode == "hidden":
            hidden.add(function_uid)
            wuids -= {d["uid"] for d in dps}
        elif mode == "read":
            hidden.discard(function_uid)
            wuids -= {d["uid"] for d in dps}
        else:
            ok = [d["uid"] for d in dps if d.get("canWrite") and d.get("type") in SUPPORTED]
            if not ok:
                raise ValueError("Diese Funktion hat keine Datenpunkte, die sicher geschrieben werden können")
            hidden.discard(function_uid)
            wuids |= set(ok)
        raw["access"]["hidden"] = sorted(hidden)
        wr["datapoints"] = sorted(wuids)
        wr.setdefault("enabled", False)
        self.save(raw)

    def set_datapoint(self, uid: str, write: bool) -> None:
        if not UID_RE.match(uid):
            raise ValueError("ungültige UID")
        ui = self.run(self._ui())
        entry = ui["datapoints"].get(uid)
        if not entry:
            raise ValueError(f"Datenpunkt {uid} nicht gefunden")
        _, d = entry
        if write and not (d.get("canWrite") and d.get("type") in SUPPORTED):
            raise ValueError("Dieser Datenpunkt kann nicht sicher geschrieben werden")
        raw = self.raw()
        wr = raw.setdefault("write", {})
        wuids = set(wr.get("datapoints", []))
        (wuids.add if write else wuids.discard)(uid)
        wr["datapoints"] = sorted(wuids)
        wr.setdefault("enabled", False)
        self.save(raw)

    def values(self, function_uid: str) -> Any:
        return self.run(self._call_tool("gira_read_values", {"function_uids": [function_uid]}))

    def diagnose(self) -> Any:
        return self.run(self._call_tool("gira_diagnose"), timeout=180)

    # ---------- Einstellungen ----------
    def settings(self) -> dict[str, Any]:
        raw = self.raw()
        x1, tls = raw.get("x1", {}), raw.get("tls", {})
        mode = "fingerprint" if tls.get("fingerprint_sha256") else ("ca_file" if tls.get("ca_file") else
                                                                     ("insecure" if tls.get("insecure_skip_verify") else "none"))
        return {"host": x1.get("host", ""), "port": x1.get("port", 443), "username": x1.get("username", ""),
                "password_set": bool(x1.get("password")), "tls_mode": mode,
                "fingerprint": tls.get("fingerprint_sha256", ""), "ca_file": tls.get("ca_file", ""),
                "config_path": str(self.path)}

    def save_settings(self, s: dict[str, Any]) -> None:
        raw = self.raw()
        x1 = raw.setdefault("x1", {})
        host = str(s.get("host", "")).strip()
        if not host or any(c in host for c in "/ \\@?#"):
            raise ValueError("Bitte eine gültige IP-Adresse oder einen Hostnamen angeben")
        port = int(s.get("port") or 443)
        if not 0 < port < 65536:
            raise ValueError("Port muss zwischen 1 und 65535 liegen")
        x1.update(host=host, port=port, username=str(s.get("username", "")).strip())
        if s.get("password"):
            x1["password"] = str(s["password"])
        x1.setdefault("client_id", "local.giramcp.mcp_server")
        mode = s.get("tls_mode")
        tls: dict[str, Any] = {}
        if mode == "fingerprint":
            fp = "".join(c for c in str(s.get("fingerprint", "")).lower() if c in "0123456789abcdef")
            if len(fp) != 64:
                raise ValueError("Der SHA-256-Fingerabdruck muss 64 Hex-Zeichen haben (‚Vom Gerät holen‘ nutzen)")
            tls["fingerprint_sha256"] = ":".join(fp[i:i + 2] for i in range(0, 64, 2)).upper()
        elif mode == "ca_file":
            tls["ca_file"] = str(s.get("ca_file", "")).strip()
        elif mode == "insecure":
            tls["insecure_skip_verify"] = True
        raw["tls"] = tls
        from_raw(raw, self.path)  # prüft vollständig, bevor gespeichert wird
        self.save(raw)
        self.last_status = None

    def fetch_fingerprint(self, host: str, port: int) -> dict[str, Any]:
        try:
            der = _fetch_der(host, int(port or 443), 8)
        except OSError as e:
            raise ValueError(f"{host}:{port} nicht erreichbar: {e}") from None
        fp = hashlib.sha256(der).hexdigest().upper()
        return {"fingerprint": ":".join(fp[i:i + 2] for i in range(0, 64, 2))}

    # ---------- Claude ----------
    def claude_state(self) -> list[dict[str, Any]]:
        cmd, args = _exe_command()
        out = []
        for p in claude_config_files():
            entry = None
            try:
                entry = json.loads(p.read_text("utf-8")).get("mcpServers", {}).get(SERVER_NAME)
            except (OSError, ValueError, AttributeError):
                pass
            ok = bool(entry) and Path(entry.get("command", "")).resolve() == Path(cmd).resolve() \
                and [str(Path(a)) for a in entry.get("args", [])][-1:] == [str(self.path)]
            out.append({"file": str(p), "registered": bool(entry), "current": ok,
                        "kind": "Store-Version" if "Claude-Data" in str(p) else "Claude Desktop"})
        return out

    def register_claude(self) -> list[dict[str, Any]]:
        cmd, args = _exe_command()
        if "/AppTranslocation/" in cmd:  # macOS startet frisch geladene Apps aus einem zufälligen Ordner
            raise ValueError("Bitte „Gira MCP.app“ zuerst in den Ordner „Programme“ verschieben, neu starten und dann eintragen.")
        files = claude_config_files()
        if not files:
            raise ValueError("Keine Claude-Desktop-Installation gefunden")
        for p in files:
            data: dict[str, Any] = {}
            if p.exists():
                data = json.loads(p.read_text("utf-8") or "{}")
                shutil.copy2(p, p.with_name(p.name + ".bak-giramcp"))
            data.setdefault("mcpServers", {})[SERVER_NAME] = {"command": cmd, "args": [*args, str(self.path)]}
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf-8")
            os.replace(tmp, p)
        return self.claude_state()

    # ---------- Protokoll ----------
    def activity(self, limit: int = 500) -> list[dict[str, Any]]:
        return read_activity(self.base, limit)[::-1]

    def activity_csv(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["Zeit", "Client", "Tool", "Argumente", "OK", "Ergebnis", "ms"])
        for e in read_activity(self.base, 100000):
            w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e.get("ts", 0))), e.get("client"), e.get("tool"),
                        e.get("args"), "ja" if e.get("ok") else "nein", e.get("result"), e.get("ms")])
        return buf.getvalue()


# ---------- Autostart (Windows-EXE: HKCU\...\Run; macOS: LaunchAgent) ----------
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "GiraMCP"
MAC_AGENT_LABEL = "local.giramcp.app"


def _mac_agent() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{MAC_AGENT_LABEL}.plist"


def autostart_enabled() -> bool | None:
    if sys.platform == "darwin":
        return _mac_agent().exists()
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return bool(winreg.QueryValueEx(k, RUN_NAME)[0])
    except OSError:
        return False


def _set_mac_autostart(on: bool, config: Path) -> None:
    import plistlib
    agent = _mac_agent()
    if not on:
        agent.unlink(missing_ok=True)
        return
    agent.parent.mkdir(parents=True, exist_ok=True)
    start = ["--app"] if getattr(sys, "frozen", False) else ["-m", "gira_mcp.app"]
    plist = {"Label": MAC_AGENT_LABEL, "RunAtLoad": True, "ProcessType": "Interactive",
             "ProgramArguments": [sys.executable, *start, str(config), "--no-window"]}
    agent.write_bytes(plistlib.dumps(plist))


def set_autostart(on: bool, config: Path | None = None) -> None:
    if sys.platform == "darwin":
        return _set_mac_autostart(on, config or config_path())
    if os.name != "nt" or not getattr(sys, "frozen", False):
        raise ValueError("Autostart gibt es nur für die Windows-EXE und unter macOS")
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, f'"{sys.executable}" --app --no-window')
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except OSError:
                pass


# ---------- HTTP ----------
def ui_html() -> bytes:
    return resources.files("gira_mcp").joinpath("ui.html").read_bytes()


def make_handler(backend: Backend, token: str, port_ref: list[int], on_change):
    class H(BaseHTTPRequestHandler):
        server_version = "GiraMCP"

        def log_message(self, *a):  # keine Konsole
            pass

        def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj: Any, status: int = 200):
            self._send(status, json.dumps(obj, ensure_ascii=False, default=str).encode(), "application/json; charset=utf-8")

        def _host_ok(self) -> bool:  # Schutz gegen DNS-Rebinding
            return self.headers.get("Host", "") in (f"127.0.0.1:{port_ref[0]}", f"localhost:{port_ref[0]}")

        def _authed(self, q: dict) -> bool:
            t = self.headers.get("X-Token") or (q.get("t") or [""])[0]
            return secrets.compare_digest(t, token)

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def _route(self, method: str):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            if u.path == "/api/ping":
                return self._json({"app": "gira-mcp", "pid": os.getpid()})
            if not self._authed(q):
                return self._send(403, "Zugriff verweigert – bitte die App über das Tray-Symbol öffnen.".encode(),
                                  "text/plain; charset=utf-8")
            if method == "GET" and u.path == "/":
                return self._send(200, ui_html(), "text/html; charset=utf-8", {
                    "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                               "script-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"})
            body: dict[str, Any] = {}
            if method == "POST":
                n = int(self.headers.get("Content-Length") or 0)
                if n > 100_000:
                    return self._json({"error": "zu groß"}, 413)
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    return self._json({"error": "ungültiges JSON"}, 400)
            try:
                res = self._dispatch(method, u.path, q, body)
            except (ValueError, ConfigError, GiraError) as e:
                return self._json({"error": scrub(str(e))}, 400)
            except Exception as e:  # noqa: BLE001
                log.exception("API-Fehler")
                return self._json({"error": f"Interner Fehler ({type(e).__name__})"}, 500)
            if isinstance(res, tuple):  # (bytes, content-type, headers)
                return self._send(200, *res)
            return self._json(res)

        def _dispatch(self, method: str, path: str, q: dict, b: dict):
            b_ = backend
            if method == "GET":
                if path == "/api/overview":
                    return b_.overview()
                if path == "/api/functions":
                    return b_.functions()
                if path == "/api/values":
                    return b_.values((q.get("f") or [""])[0])
                if path == "/api/activity":
                    return {"entries": b_.activity(int((q.get("limit") or ["500"])[0]))}
                if path == "/api/activity.csv":
                    return (b_.activity_csv().encode("utf-8-sig"), "text/csv; charset=utf-8",
                            {"Content-Disposition": 'attachment; filename="gira-mcp-protokoll.csv"'})
                if path == "/api/settings":
                    return b_.settings()
            if method == "POST":
                if path == "/api/status":
                    st = b_.check_status()
                    on_change()
                    return st
                if path == "/api/toggle":
                    b_.toggle(mcp=b.get("mcp"), write=b.get("write"))
                    on_change()
                    return b_.overview()
                if path == "/api/mode":
                    b_.set_mode(str(b.get("uid", "")), str(b.get("mode", "")))
                    return {"ok": True}
                if path == "/api/datapoint":
                    b_.set_datapoint(str(b.get("uid", "")), bool(b.get("write")))
                    return {"ok": True}
                if path == "/api/diagnose":
                    return b_.diagnose()
                if path == "/api/settings":
                    b_.save_settings(b)
                    return {"ok": True, "status": b_.check_status()}
                if path == "/api/fingerprint":
                    return b_.fetch_fingerprint(str(b.get("host", "")), int(b.get("port") or 443))
                if path == "/api/claude":
                    return {"claude": b_.register_claude()}
                if path == "/api/autostart":
                    set_autostart(bool(b.get("on")), backend.path)
                    return {"autostart": autostart_enabled()}
            raise ValueError(f"Unbekannter Aufruf {method} {path}")

    return H


def find_edge() -> str | None:
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.exists():
                return str(p)
    return shutil.which("msedge")


def find_mac_browser() -> str | None:
    """Chrome oder Edge (können ein Fenster ohne Adressleiste öffnen)."""
    for base in (Path("/Applications"), Path.home() / "Applications"):
        for name in ("Google Chrome", "Microsoft Edge"):
            p = base / f"{name}.app" / "Contents" / "MacOS" / name
            if p.exists():
                return str(p)
    return None


def open_window(url: str) -> None:
    edge = find_mac_browser() if sys.platform == "darwin" else find_edge()
    if edge:
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        subprocess.Popen([edge, f"--app={url}", "--window-size=1180,820"], creationflags=flags, close_fds=True)
    else:
        webbrowser.open(url)


def existing_instance(base: Path) -> str | None:
    """URL einer bereits laufenden App, sonst None."""
    try:
        info = json.loads((base / APP_FILE).read_text("utf-8"))
        if not pid_alive(int(info["pid"])):
            return None
        with urllib.request.urlopen(f"http://127.0.0.1:{info['port']}/api/ping", timeout=2) as r:
            if json.loads(r.read()).get("app") == "gira-mcp":
                return f"http://127.0.0.1:{info['port']}/?t={info['token']}"
    except (OSError, ValueError, KeyError):
        return None
    return None


# ---------- Tray ----------
def _icon_image(color: str):
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(32, 37, 43, 255))
    # stilisiertes Haus
    d.polygon([(32, 14), (14, 30), (50, 30)], fill=(235, 238, 241, 255))
    d.rectangle((19, 30, 45, 48), fill=(235, 238, 241, 255))
    d.ellipse((38, 36, 58, 56), fill=color, outline=(32, 37, 43, 255), width=3)
    return img


COLORS = {"ok": "#2fb36d", "paused": "#e0a400", "error": "#e5484d", "unknown": "#8a919a"}


def tray_state(backend: Backend) -> str:
    try:
        ov_raw = backend.raw()
    except ConfigError:
        return "error"
    if not ov_raw.get("mcp", {}).get("enabled", True):
        return "paused"
    st = backend.last_status
    if st is None:
        return "unknown"
    return "ok" if st.get("authenticated") else "error"


def run_tray(backend: Backend, url: str, stop_server) -> None:
    import pystray

    def raw_flag(sec: str, key: str, default: bool) -> bool:
        try:
            return bool(backend.raw().get(sec, {}).get(key, default))
        except ConfigError:
            return default

    def refresh():
        s = tray_state(backend)
        icon.icon = _icon_image(COLORS[s])
        label = {"ok": "verbunden", "paused": "pausiert", "error": "Fehler", "unknown": "…"}[s]
        icon.title = f"Gira MCP – {label}"
        icon.update_menu()

    def toggle_mcp(_icon, _item):
        backend.toggle(mcp=not raw_flag("mcp", "enabled", True))
        refresh()

    def toggle_write(_icon, _item):
        backend.toggle(write=not raw_flag("write", "enabled", False))
        refresh()

    def quit_(_icon, _item):
        icon.stop()
        stop_server()

    menu = pystray.Menu(
        pystray.MenuItem("Gira MCP öffnen", lambda *_: open_window(url), default=True),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("MCP aktiv", toggle_mcp, checked=lambda _i: raw_flag("mcp", "enabled", True)),
        pystray.MenuItem("Schreiben erlaubt", toggle_write, checked=lambda _i: raw_flag("write", "enabled", False)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Beenden", quit_),
    )
    icon = pystray.Icon("gira-mcp", _icon_image(COLORS["unknown"]), "Gira MCP", menu)

    # macOS: Menüleiste nur vom Hauptthread aus ändern – sonst beendet AppKit den ganzen Prozess (und mit ihm die Oberfläche).
    if sys.platform == "darwin":
        from PyObjCTools import AppHelper

        def on_main(fn):
            AppHelper.callAfter(fn)
    else:
        def on_main(fn):
            fn()

    def safe_refresh():
        try:
            refresh()
        except Exception:  # noqa: BLE001
            log.exception("Tray-Symbol konnte nicht aktualisiert werden")

    def poll():
        while True:
            try:
                backend.check_status()
            except Exception:  # noqa: BLE001
                pass
            on_main(safe_refresh)
            time.sleep(60)

    if sys.platform == "darwin":
        try:
            _handle_reopen(url)
        except Exception:  # noqa: BLE001
            log.exception("Erneutes Öffnen wird nicht abgefangen")

    def setup(i):
        on_main(lambda: setattr(i, "visible", True))
        threading.Thread(target=poll, daemon=True).start()

    icon.run(setup=setup)


_reopen_delegate = None  # AppKit hält nur eine schwache Referenz


def _handle_reopen(url: str) -> None:
    """macOS: Doppelklick auf die schon laufende App startet keinen zweiten Prozess – dann das Fenster öffnen."""
    global _reopen_delegate
    import AppKit
    from Foundation import NSObject

    class GiraReopenDelegate(NSObject):
        def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _visible):
            open_window(url)
            return False

    _reopen_delegate = GiraReopenDelegate.alloc().init()
    AppKit.NSApplication.sharedApplication().setDelegate_(_reopen_delegate)


# ---------- Start ----------
def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="gira-mcp --app", description="Gira-MCP-App")
    ap.add_argument("config", nargs="?", help="Pfad zur config.toml (Standard: neben der EXE)")
    ap.add_argument("--app", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--no-tray", action="store_true", help="ohne Tray-Symbol (läuft bis Strg+C)")
    ap.add_argument("--no-window", action="store_true", help="Fenster nicht öffnen")
    ap.add_argument("--port", type=int, default=0, help=f"Port (Standard {DEFAULT_PORT}, sonst frei)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr or io.StringIO())

    backend = Backend(args.config)
    backend.base.mkdir(parents=True, exist_ok=True)
    if getattr(sys, "frozen", False) and sys.platform == "darwin":  # ohne Konsole: Protokoll in eine Datei
        handler_ = logging.FileHandler(backend.base / "app.log", encoding="utf-8")
        handler_.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logging.getLogger().addHandler(handler_)
    url = existing_instance(backend.base)
    if url:
        if not args.no_window:
            open_window(url)
        return

    token = secrets.token_urlsafe(24)
    port_ref = [0]
    changed = threading.Event()
    handler = make_handler(backend, token, port_ref, changed.set)
    httpd = None
    for port in ([args.port] if args.port else [DEFAULT_PORT, 0]):
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
            break
        except OSError:
            continue
    if httpd is None:
        sys.exit("Kein freier Port für die Oberfläche")
    port_ref[0] = httpd.server_address[1]
    url = f"http://127.0.0.1:{port_ref[0]}/?t={token}"
    app_file = backend.base / APP_FILE
    try:
        app_file.write_text(json.dumps({"pid": os.getpid(), "port": port_ref[0], "token": token}), "utf-8")
        if os.name == "posix":
            app_file.chmod(0o600)  # enthält das Zugriffstoken der Oberfläche
    except OSError:
        pass
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    log.info("Gira-MCP-App läuft auf Port %s", port_ref[0])  # URL enthält das Token, nicht protokollieren
    if sys.stdout and args.no_tray:
        print(url, flush=True)

    def stop():
        httpd.shutdown()
        try:
            if json.loads(app_file.read_text("utf-8")).get("pid") == os.getpid():
                app_file.unlink()
        except (OSError, ValueError):
            pass

    threading.Thread(target=backend.check_status, daemon=True).start()
    if not args.no_window:
        open_window(url)
    if not args.no_tray:
        try:
            run_tray(backend, url, stop)
            return
        except Exception:  # noqa: BLE001 – ohne Tray-Symbol weiterlaufen, die Oberfläche bleibt erreichbar
            log.exception("Tray-Symbol nicht verfügbar – die App läuft ohne weiter")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        stop()


if __name__ == "__main__":
    main()

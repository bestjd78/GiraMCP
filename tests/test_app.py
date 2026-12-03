"""Server-Laufzeit (Neuladen, Pause, Verbergen, Protokoll, Diagnose) und die App-API gegen den simulierten X1."""
import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
from mcp import Client

from gira_mcp import app as appmod
from gira_mcp.config import dumps_raw, from_raw, load_config, load_raw, save_raw
from gira_mcp.runtime import LiveConfig, list_servers, read_activity
from gira_mcp.server import build_server
from tests.fake_x1 import PASSWORD, USER


def write_cfg(tmp_path, x1, **sections):
    raw = {"x1": {"host": "127.0.0.1", "port": x1.port, "username": USER, "password": PASSWORD, "timeout": 5},
           "tls": {"ca_file": "x1.pem"}}
    for k, v in sections.items():
        raw[k] = v
    p = tmp_path / "config.toml"
    save_raw(raw, p)
    return p


def bump(p):
    """Sicherstellen, dass die Änderung erkannt wird (Dateisysteme mit grober Zeitauflösung)."""
    t = time.time() + 5
    os.utime(p, (t, t))


def edit(p, fn):
    raw = load_raw(p)
    fn(raw)
    save_raw(raw, p)
    bump(p)


async def call(c, tool, args=None):
    r = await c.call_tool(tool, args or {})
    return r.is_error, (r.structured_content if not r.is_error else r.content[0].text)


# ---------- Konfiguration ----------
def test_config_roundtrip_and_bom(tmp_path):
    raw = {"x1": {"host": "x1.local", "username": "a\"b", "password": 'p\\w"ü\t'},
           "tls": {"fingerprint_sha256": "AA:BB"}, "write": {"enabled": True, "datapoints": ["a02b", "a001"]},
           "mcp": {"enabled": False}, "access": {"hidden": ["a00i"]}}
    p = tmp_path / "config.toml"
    save_raw(raw, p)
    assert load_raw(p) == raw
    cfg = load_config(p)
    assert cfg.password == 'p\\w"ü\t' and cfg.write_uids == {"a02b", "a001"} and not cfg.mcp_enabled
    assert cfg.hidden_functions == {"a00i"}
    p.write_bytes(b"\xef\xbb\xbf" + dumps_raw(raw).encode())          # UTF-8 mit BOM (PowerShell 5.1)
    assert load_config(p).host == "x1.local"
    with pytest.raises(Exception):
        from_raw({**raw, "access": {"hidden": ["../x"]}}, p)


# ---------- Neuladen, Pause, Verbergen, Protokoll ----------
async def test_live_reload_pause_hide_and_activity(x1_v3, tmp_path):
    p = write_cfg(tmp_path, x1_v3)
    live = LiveConfig(p)
    srv = build_server(live.cfg, live=live, base=tmp_path)
    async with Client(srv) as c:
        err, fl = await call(c, "gira_list_functions")
        assert not err and fl["count"] == 9
        assert list_servers(tmp_path), "Server meldet sich für die App an"

        edit(p, lambda r: r.setdefault("mcp", {}).update(enabled=False))           # Hauptschalter aus, ohne Neustart
        err, msg = await call(c, "gira_list_functions")
        assert err and "pausiert" in msg
        err, st = await call(c, "gira_status")
        assert not err and st["mcp_enabled"] is False

        edit(p, lambda r: (r["mcp"].update(enabled=True), r.setdefault("access", {}).update(hidden=["a029"])))
        err, fl = await call(c, "gira_list_functions")
        assert not err and "a029" not in {f["uid"] for f in fl["functions"]}
        err, msg = await call(c, "gira_read_value", {"uid": "a02b"})              # Datenpunkt der verborgenen Funktion
        assert err and "existiert" in msg

        err, msg = await call(c, "gira_set", {"function": "Steckdose", "value": 1})
        assert err and "ausgeschaltet" in msg
        edit(p, lambda r: r.update(write={"enabled": True, "datapoints": ["b002"]}))  # Freigabe ohne Neustart
        err, out = await call(c, "gira_set", {"function": "Steckdose", "value": "ein"})
        assert not err and out["written"] == 1 and x1_v3.values["b002"] == "1"

        p.write_text("[x1\nkaputt", "utf-8"); bump(p)                              # ungültiges TOML: letzte gültige bleibt
        err, st = await call(c, "gira_status")
        assert not err and "config_warning" in st

    log = read_activity(tmp_path)
    tools = [e["tool"] for e in log]
    assert tools.count("gira_list_functions") == 3 and "gira_set" in tools
    w = [e for e in log if e["write"] and e["ok"]]
    assert w and "Steckdose" in w[0]["result"]
    assert any(not e["ok"] and "pausiert" in e["result"] for e in log)
    assert PASSWORD not in (tmp_path / "activity.jsonl").read_text("utf-8")
    assert not list_servers(tmp_path), "Abmeldung beim Beenden"


# ---------- Leere Werte und Diagnose ----------
async def test_empty_values_and_diagnose(x1_v3, tmp_path):
    srv = build_server(load_config(write_cfg(tmp_path, x1_v3)))
    async with Client(srv) as c:
        err, rv = await call(c, "gira_read_value", {"uid": "h002"})
        assert not err and rv["status"] == "no_status_yet" and "L-Flag" in rv["hint"]
        err, rv = await call(c, "gira_read_value", {"uid": "g002"})
        assert rv["status"] == "command_only" and "hint" not in rv
        err, out = await call(c, "gira_read_values", {"query": "jalousie ess"})
        by = {r["name"]: r["status"] for r in out["values"]}
        assert by == {"Position": "no_status_yet", "Slat-Position": "ok", "Step-Up-Down": "command_only"}
        assert "hint_no_status_yet" in out
        err, d = await call(c, "gira_diagnose")
        assert not err and [r["uid"] for r in d["no_status_yet"]] == ["h002"] and d["command_only"] == 2
        assert d["ok"] == d["count"] - 3 and not d["errors"]
        err, dp = await call(c, "gira_get_datapoints", {"function_uid": "h001"})
        assert {x["name"]: x["command_only"] for x in dp["datapoints"]} == {"Position": False, "Slat-Position": False,
                                                                             "Step-Up-Down": True}


def test_empty_text_is_a_value():
    from gira_mcp.server import present
    assert present({"displayName": "Sonos"}, {"type": "String", "name": "Title"}, "")["status"] == "ok"
    assert present({"displayName": "X"}, {"type": "Percent", "name": "Position"}, "")["status"] == "no_status_yet"


# ---------- App-API ----------
@pytest.fixture
def app_http(x1_v3, tmp_path, monkeypatch):
    p = write_cfg(tmp_path, x1_v3)
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    (tmp_path / "roaming" / "Claude").mkdir(parents=True)
    (tmp_path / "roaming" / "Claude" / "claude_desktop_config.json").write_text(json.dumps({"preferences": {"x": 1}}), "utf-8")
    backend = appmod.Backend(p)
    token, port_ref = "tok-123", [0]
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), appmod.make_handler(backend, token, port_ref, lambda: None))
    port_ref[0] = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def req(path, body=None, token=token, host=None):
        r = urllib.request.Request(f"http://127.0.0.1:{port_ref[0]}{path}", method="POST" if body is not None else "GET",
                                   data=json.dumps(body).encode() if body is not None else None,
                                   headers={"X-Token": token, "Content-Type": "application/json",
                                            **({"Host": host} if host else {})})
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                data = resp.read()
                return resp.status, (json.loads(data) if "json" in resp.headers.get("Content-Type", "") else data)
        except urllib.error.HTTPError as e:
            data = e.read()
            return e.code, (json.loads(data) if "json" in (e.headers.get("Content-Type") or "") else data)

    yield req, p, tmp_path
    httpd.shutdown()


def test_app_security(app_http):
    req, *_ = app_http
    assert req("/api/overview", token="falsch")[0] == 403
    assert req("/api/overview", host="evil.example:80")[0] == 403
    assert req("/api/ping", token="")[0] == 200                       # nur Lebenszeichen ohne Token
    st, html = req("/")
    assert st == 200 and b"Gira MCP" in html
    st, s = req("/api/settings")
    assert st == 200 and s["password_set"] and PASSWORD not in json.dumps(s)


def test_app_rights_toggles_and_values(app_http):
    req, p, tmp = app_http
    st, ov = req("/api/overview")
    assert st == 200 and ov["mcp_enabled"] and not ov["write_enabled"] and ov["config_error"] is None
    st, fl = req("/api/functions")
    by = {f["uid"]: f for f in fl["functions"]}
    assert len(by) == 9 and by["a029"]["mode"] == "read" and by["c001"]["writable"] is False
    assert req("/api/mode", {"uid": "a029", "mode": "write"})[0] == 200
    assert set(load_raw(p)["write"]["datapoints"]) == {"a02a", "a02b"}        # Shift (Percentage) nicht schreibbar
    assert req("/api/mode", {"uid": "c001", "mode": "write"})[0] == 400       # nichts Schreibbares
    assert req("/api/datapoint", {"uid": "a02a", "write": False})[0] == 200
    assert load_raw(p)["write"]["datapoints"] == ["a02b"]
    assert req("/api/datapoint", {"uid": "a02c", "write": True})[0] == 400
    assert req("/api/mode", {"uid": "b001", "mode": "hidden"})[0] == 200
    assert load_raw(p)["access"]["hidden"] == ["b001"]
    st, fl = req("/api/functions")
    assert {f["uid"]: f["mode"] for f in fl["functions"]}["b001"] == "hidden"
    assert req("/api/toggle", {"mcp": False})[1]["mcp_enabled"] is False
    assert req("/api/toggle", {"write": True})[1]["write_enabled"] is True
    assert load_raw(p)["mcp"]["enabled"] is False
    st, v = req("/api/values?f=f001")
    assert st == 200 and {r["display"] for r in v["values"]} == {"19.54 °C", "19.5 °C"}  # auch bei pausiertem MCP
    st, d = req("/api/diagnose", {})
    assert st == 200 and d["no_status_yet"][0]["uid"] == "h002"
    st, s = req("/api/status", {})
    assert st == 200 and s["authenticated"]


def test_app_settings_fingerprint_and_claude(app_http, x1_v3):
    req, p, tmp = app_http
    st, fp = req("/api/fingerprint", {"host": "127.0.0.1", "port": x1_v3.port})
    assert st == 200 and fp["fingerprint"].replace(":", "").lower() == x1_v3.fingerprint
    assert req("/api/settings", {"host": "127.0.0.1", "port": x1_v3.port, "username": USER, "tls_mode": "fingerprint",
                                 "fingerprint": "zu kurz"})[0] == 400
    st, r = req("/api/settings", {"host": "127.0.0.1", "port": x1_v3.port, "username": USER, "password": "",
                                  "tls_mode": "fingerprint", "fingerprint": fp["fingerprint"]})
    assert st == 200 and r["status"]["authenticated"]                          # Passwort unverändert übernommen
    raw = load_raw(p)
    assert raw["x1"]["password"] == PASSWORD and "ca_file" not in raw["tls"] and raw["tls"]["fingerprint_sha256"]
    st, ov = req("/api/overview")
    assert [c["registered"] for c in ov["claude"]] == [False]
    st, r = req("/api/claude", {})
    assert st == 200 and r["claude"][0]["current"]
    data = json.loads((tmp / "roaming" / "Claude" / "claude_desktop_config.json").read_text("utf-8"))
    assert data["preferences"] == {"x": 1} and data["mcpServers"]["gira-x1"]["args"][-1] == str(p.resolve())
    assert (tmp / "roaming" / "Claude" / "claude_desktop_config.json.bak-giramcp").exists()


def test_mac_autostart_launch_agent(tmp_path, monkeypatch):
    import plistlib
    from pathlib import Path
    monkeypatch.setattr(appmod.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    cfg = tmp_path / "Library" / "Application Support" / "GiraMCP" / "config.toml"
    assert appmod.autostart_enabled() is False
    appmod.set_autostart(True, cfg)
    agent = tmp_path / "Library" / "LaunchAgents" / "local.giramcp.app.plist"
    pl = plistlib.loads(agent.read_bytes())
    assert pl["RunAtLoad"] and pl["ProgramArguments"][1:] == ["-m", "gira_mcp.app", str(cfg), "--no-window"]
    assert appmod.autostart_enabled() is True
    appmod.set_autostart(False, cfg)
    assert not agent.exists() and appmod.autostart_enabled() is False

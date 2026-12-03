import json
import sys
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from gira_mcp.client import GiraAuthError, GiraClient, GiraConnectionError, GiraTlsError
from gira_mcp.server import build_server
from gira_mcp.values import coerce
from tests.conftest import make_cfg
from tests.fake_x1 import PASSWORD, USER

ROOT = Path(__file__).resolve().parent.parent


async def call(server, tool, args=None):
    async with Client(server) as c:
        r = await c.call_tool(tool, args or {})
        return r.is_error, (r.structured_content if not r.is_error else r.content[0].text)


# ---- Anmeldung, Funktionen, Lesen (v3) ----
async def test_v3_login_list_read(x1_v3, tmp_path):
    cfg = make_cfg(x1_v3, tmp_path)
    srv = build_server(cfg)
    err, st = await call(srv, "gira_status")
    assert not err and st["api_version"] == "3" and st["firmware"] == "4.0.348.0" and st["authenticated"]
    err, fl = await call(srv, "gira_list_functions")
    assert fl["count"] == 9 and {f["uid"] for f in fl["functions"]} == {"a029", "b001", "c001", "d001", "d003", "e001", "f001",
                                                                        "g001", "h001"}
    err, fl = await call(srv, "gira_list_functions", {"room": "küche"})
    assert {f["uid"] for f in fl["functions"]} == {"b001", "c001"}
    err, dp = await call(srv, "gira_get_datapoints", {"function_uid": "a029"})
    b = next(d for d in dp["datapoints"] if d["uid"] == "a02b")
    assert b["type"] == "Percent" and b["operations"] == ["read", "write", "event"] and not b["write_enabled"]
    err, rv = await call(srv, "gira_read_value", {"uid": "a02b"})
    assert rv["value"] == "20"
    # v3: Token per Bearer-Header, nie in der URL
    assert all("token=" not in p for _, p, _ in x1_v3.log)
    assert ("GET", "/api/v3/values/a02b", "Bearer") in x1_v3.log


async def test_read_rejects_unreadable_and_bad_uid(x1_v3, tmp_path):
    srv = build_server(make_cfg(x1_v3, tmp_path))
    assert (await call(srv, "gira_read_value", {"uid": "a02c"}))[0]       # canRead = false
    assert (await call(srv, "gira_read_value", {"uid": "../x"}))[0]       # Pfad-Injection
    assert (await call(srv, "gira_read_value", {"uid": "zzzz"}))[0]       # unbekannt


# ---- v2-Fallback ----
async def test_v2_fallback(x1_v2, tmp_path):
    srv = build_server(make_cfg(x1_v2, tmp_path))
    err, st = await call(srv, "gira_status")
    assert st["api_version"] == "2" and st["firmware"] == "2.4.415.0"
    err, rv = await call(srv, "gira_read_value", {"uid": "a02b"})
    assert rv["value"] == "20"
    assert ("GET", "/api/v3/", "") in x1_v2.log                           # v3 zuerst probiert
    assert any("/api/v2/values/a02b?token=" in p for _, p, _ in x1_v2.log)  # v2: Token in der URL
    assert not any(a == "Bearer" for *_, a in x1_v2.log)
    # v2-Token taucht in keiner MCP-Antwort auf
    for tool, args in (("gira_status", {}), ("gira_list_functions", {}), ("gira_read_value", {"uid": "a02b"})):
        _, out = await call(srv, tool, args)
        assert not any(t in json.dumps(out) for t in x1_v2.tokens)


async def test_invalid_token_reregisters(x1_v3, tmp_path):
    c = GiraClient(make_cfg(x1_v3, tmp_path))
    assert await c.get_value("a02b") == "20"
    x1_v3.tokens.clear()
    assert await c.get_value("a02b") == "20"
    await c.aclose()


# ---- Fehlerfälle: Auth, TLS, Verbindung ----
async def test_auth_error(x1_v3, tmp_path):
    c = GiraClient(make_cfg(x1_v3, tmp_path, password="falsch"))
    with pytest.raises(GiraAuthError):
        await c.connect()
    st = await GiraClient(make_cfg(x1_v3, tmp_path, password="falsch")).status()
    assert st["reachable"] and not st["authenticated"] and st["error"]["kind"] == "auth"


async def test_tls_errors(x1_v3, tmp_path):
    from tests.fake_x1 import make_cert
    other_pem, _, other_fp = make_cert("anderer")
    (tmp_path / "other.pem").write_bytes(other_pem)
    with pytest.raises(GiraTlsError):   # Vertrauensdatei passt nicht zum Gerät
        await GiraClient(make_cfg(x1_v3, tmp_path, ca_file=str(tmp_path / "other.pem"))).probe()
    with pytest.raises(GiraTlsError):   # falscher Fingerabdruck
        await GiraClient(make_cfg(x1_v3, tmp_path, ca_file=None, fingerprint_sha256=other_fp)).probe()
    ok = GiraClient(make_cfg(x1_v3, tmp_path, ca_file=None, fingerprint_sha256=x1_v3.fingerprint.upper()))
    assert (await ok.probe())["version"] == "3"
    st = await GiraClient(make_cfg(x1_v3, tmp_path, ca_file=str(tmp_path / "other.pem"))).status()
    assert st["error"]["kind"] == "tls" and not st["reachable"]


async def test_connection_error(x1_v3, tmp_path):
    cfg = make_cfg(x1_v3, tmp_path, port=1)
    with pytest.raises(GiraConnectionError):
        await GiraClient(cfg).probe()


# ---- Schreibsperre und freigegebene Schreibvorgänge ----
async def test_write_off_by_default(x1_v3, tmp_path):
    # Schreibtools sind immer gelistet (Freigabe kann ohne Neustart kommen), schreiben aber nur mit Freigabe
    for cfg in (make_cfg(x1_v3, tmp_path),                                              # Schreiben aus
                make_cfg(x1_v3, tmp_path, write_uids=frozenset({"a02b"})),               # UID vorgemerkt, Schreiben aus
                make_cfg(x1_v3, tmp_path, write_enabled=True)):                          # an, aber keine UID
        srv = build_server(cfg)
        err, msg = await call(srv, "gira_write_value", {"uid": "a02b", "value": 70})
        assert err and ("ausgeschaltet" in msg or "nicht für Schreibzugriffe freigegeben" in msg)
        err, msg = await call(srv, "gira_set", {"function": "Lampe Links", "datapoint": "Brightness", "value": 70})
        assert err
    assert x1_v3.values["a02b"] == "20" and not any(m == "PUT" for m, *_ in x1_v3.log)


async def test_write_allowlist_and_validation(x1_v3, tmp_path):
    cfg = make_cfg(x1_v3, tmp_path, write_enabled=True, write_uids=frozenset({"a02b", "c002", "a02a"}))
    srv = build_server(cfg)
    err, out = await call(srv, "gira_write_value", {"uid": "a02b", "value": 70})
    assert not err and out["written"] == 70 and x1_v3.values["a02b"] == "70"
    assert (await call(srv, "gira_write_value", {"uid": "a02b", "value": "35"}))[1]["written"] == 35
    for uid, val in (("b002", 1),            # nicht freigegeben
                     ("c002", 5),            # freigegeben, aber laut API nicht schreibbar
                     ("a02b", 150),          # außerhalb 0..100
                     ("a02b", "abc"),        # falscher Typ
                     ("a02a", 2),            # Switch nur 0/1
                     ("a02c", 10)):          # nicht freigegeben (Shift)
        err, msg = await call(srv, "gira_write_value", {"uid": uid, "value": val})
        assert err, (uid, val)
    assert x1_v3.values["a02b"] == "35" and x1_v3.values["b002"] == "0" and x1_v3.values["c002"] == "11.5"
    assert (await call(srv, "gira_write_value", {"uid": "a02a", "value": True}))[1]["written"] == 1


def test_coerce():
    assert coerce("Percent", "70") == 70 and coerce("Byte", 255) == 255 and coerce("Bool", "false") == 0
    for t, v in (("Percent", -1), ("Byte", 256), ("Byte", 1.5), ("Float", float("nan")), ("Json", "{}"), (None, 1), ("Switch", "2")):
        with pytest.raises(ValueError):
            coerce(t, v)


# ---- Suche, mehrere Werte, Einheiten, sprechende Namen ----
async def test_list_functions_query(x1_v3, tmp_path):
    srv = build_server(make_cfg(x1_v3, tmp_path))
    _, fl = await call(srv, "gira_list_functions", {"query": "co2"})
    assert {f["uid"] for f in fl["functions"]} == {"d001", "d003"}
    _, fl = await call(srv, "gira_list_functions", {"query": "LAMPE wohnzimmer"})   # Wörter aus Name + Raum
    assert [f["uid"] for f in fl["functions"]] == ["a029"]


async def test_read_values(x1_v3, tmp_path):
    srv = build_server(make_cfg(x1_v3, tmp_path))
    err, out = await call(srv, "gira_read_values", {"query": "co2"})
    assert not err and out["count"] == 1                       # d001 und d003 teilen sich d002
    row = out["values"][0]
    assert row["uid"] == "d002" and row["number"] == 1792 and row["unit"] == "ppm" and row["display"] == "1792 ppm"
    assert row["label"] == "CO2 Schlafzimmer" and len(row["also"]) == 1
    _, out = await call(srv, "gira_read_values", {"query": "feuchte"})
    assert out["values"][0]["display"] == "55.44 %" and out["values"][0]["room"] == "Haus / Luftgüte"
    _, out = await call(srv, "gira_read_values", {"room": "wohnzimmer"})
    by = {r["name"]: r for r in out["values"]}
    assert set(by) == {"OnOff", "Brightness"}                  # Shift ist nicht lesbar
    assert by["OnOff"]["display"] == "ein" and by["Brightness"]["display"] == "20 %"
    assert by["Brightness"]["label"] == "Lampe Links – Brightness"
    _, out = await call(srv, "gira_read_values", {"room": "küche"})
    assert {r["display"] for r in out["values"]} == {"aus", "11.5 °C"}
    # Funktionsweise Abfrage: eine Anfrage pro Funktion, nicht pro Datenpunkt
    assert ("GET", "/api/v3/values/a029", "Bearer") in x1_v3.log
    assert (await call(srv, "gira_read_values", {}))[0]                       # ohne Auswahl abgelehnt
    assert (await call(srv, "gira_read_values", {"query": "a", "limit": 1}))[0]  # zu viele Treffer
    assert (await call(srv, "gira_read_values", {"function_uids": ["zz99"]}))[0]


async def test_read_value_presentation(x1_v3, tmp_path):
    srv = build_server(make_cfg(x1_v3, tmp_path))
    _, rv = await call(srv, "gira_read_value", {"uid": "d002"})
    assert rv["value"] == "1792" and rv["display"] == "1792 ppm" and rv["room"]  # geteilter Datenpunkt: Raum einer der Funktionen
    _, dp = await call(srv, "gira_get_datapoints", {"function_uid": "e001"})
    assert dp["datapoints"][0]["unit"] == "%"
    _, out = await call(srv, "gira_read_values", {"query": "heizung"})
    by = {r["name"]: r for r in out["values"]}
    assert by["Current"]["type"] == "Temperature" and by["Current"]["display"] == "19.54 °C"   # Alias Current -> Temperature
    assert by["Set-Point"]["display"] == "19.5 °C" and by["Current"]["label"] == "Heizung Bad – Current"


async def test_set_by_name(x1_v3, tmp_path):
    err, msg = await call(build_server(make_cfg(x1_v3, tmp_path)), "gira_set", {"function": "Steckdose", "value": 1})
    assert err and "ausgeschaltet" in msg                        # ohne Freigabe wird nichts geschrieben
    cfg = make_cfg(x1_v3, tmp_path, write_enabled=True, write_uids=frozenset({"a02b", "b002"}))
    srv = build_server(cfg)
    err, out = await call(srv, "gira_set", {"function": "lampe links", "datapoint": "brightness", "value": 40})
    assert not err and out["written"] == 40 and x1_v3.values["a02b"] == "40"
    err, out = await call(srv, "gira_set", {"function": "Steckdose", "value": "ein"})   # einziger freigegebener Datenpunkt
    assert not err and x1_v3.values["b002"] == "1"
    err, out = await call(srv, "gira_set", {"function": "a029", "datapoint": "OnOff", "value": 0})
    assert err and "nicht für Schreibzugriffe freigegeben" in out
    err, out = await call(srv, "gira_set", {"function": "co2", "value": 1})            # mehrdeutig
    assert err and "mehrdeutig" in out
    err, out = await call(srv, "gira_set", {"function": "Lampe Links", "datapoint": "Farbe", "value": 1})
    assert err and "Brightness" in out
    assert x1_v3.values["a02a"] == "1"


# ---- stdio: echter Subprozess, Tools auflisten, Lesetool, keine Geheimnisse in stderr ----
async def test_stdio_subprocess(x1_v2, tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(f'[x1]\nhost="127.0.0.1"\nport={x1_v2.port}\nusername="{USER}"\npassword="{PASSWORD}"\n'
                        f'[tls]\nca_file="x1.pem"\n')
    errlog = tmp_path / "stderr.log"
    # stderr im Kindprozess in eine Datei umleiten (plattformunabhängig, ohne sh)
    boot = (f"import sys, runpy; sys.stderr = open({str(errlog)!r}, 'w', encoding='utf-8'); "
            f"sys.argv = ['gira_mcp', {str(cfg_file)!r}]; runpy.run_module('gira_mcp', run_name='__main__')")
    params = StdioServerParameters(command=sys.executable, args=["-c", boot], cwd=ROOT)
    async with Client(params) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        assert names == {"gira_status", "gira_list_functions", "gira_get_datapoints", "gira_read_value", "gira_read_values",
                         "gira_diagnose", "gira_write_value", "gira_set"}
        r = await c.call_tool("gira_read_value", {"uid": "a02b"})
        assert not r.is_error and r.structured_content["value"] == "20"
    logs = errlog.read_text()
    assert PASSWORD not in logs and not any(t in logs for t in x1_v2.tokens)

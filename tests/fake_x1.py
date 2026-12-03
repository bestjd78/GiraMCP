"""Simulierter Gira X1 (HTTPS, selbstsigniertes Zertifikat) nach Gira IoT REST API v3 bzw. v2."""
from __future__ import annotations

import datetime
import json
import re
import secrets
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

USER, PASSWORD = "device", "s3cret-pw"

UICONFIG = {
    "uid": "a036",
    "functions": [
        {"uid": "a029", "functionType": "de.gira.schema.functions.KNX.Light", "channelType": "de.gira.schema.channels.KNX.Dimmer",
         "displayName": "Lampe Links", "iconID": -1,
         "dataPoints": [{"uid": "a02a", "name": "OnOff", "canRead": True, "canWrite": True, "canEvent": True},
                        {"uid": "a02b", "name": "Brightness", "canRead": True, "canWrite": True, "canEvent": True},
                        {"uid": "a02c", "name": "Shift", "canRead": False, "canWrite": True, "canEvent": False}]},
        {"uid": "b001", "functionType": "de.gira.schema.functions.Switch", "channelType": "de.gira.schema.channels.Switch",
         "displayName": "Steckdose", "iconID": -1,
         "dataPoints": [{"uid": "b002", "name": "OnOff", "canRead": True, "canWrite": True, "canEvent": True}]},
        {"uid": "c001", "functionType": "de.gira.schema.functions.KNX.WeatherInformation",
         "channelType": "de.gira.schema.channels.KNX.WeatherInformation", "displayName": "Wetter", "iconID": -1,
         "dataPoints": [{"uid": "c002", "name": "Outdoor-Temperature", "canRead": True, "canWrite": False, "canEvent": True}]},
        # Messwerte wie am echten X1: Float-Kanal mit einem Datenpunkt "Float"; d003 teilt sich den Datenpunkt mit d001
        {"uid": "d001", "functionType": "de.gira.schema.functions.NumericFloatStatus", "channelType": "de.gira.schema.channels.Float",
         "displayName": "CO2 Schlafzimmer", "iconID": -1,
         "dataPoints": [{"uid": "d002", "name": "Float", "canRead": True, "canWrite": True, "canEvent": True}]},
        {"uid": "d003", "functionType": "de.gira.schema.functions.NumericFloatStatus", "channelType": "de.gira.schema.channels.Float",
         "displayName": "Schlafzimmer CO2", "iconID": -1,
         "dataPoints": [{"uid": "d002", "name": "Float", "canRead": True, "canWrite": True, "canEvent": True}]},
        {"uid": "e001", "functionType": "de.gira.schema.functions.NumericFloatStatus", "channelType": "de.gira.schema.channels.Float",
         "displayName": "Luftfeuchte Bad", "iconID": -1,
         "dataPoints": [{"uid": "e002", "name": "Float", "canRead": True, "canWrite": True, "canEvent": True}]},
        # Heizung wie am echten X1: Ist-Temperatur heißt "Current" (Doku: "Temperature")
        {"uid": "f001", "functionType": "de.gira.schema.functions.KNX.HeatingCooling",
         "channelType": "de.gira.schema.channels.KNX.HeatingCoolingSwitchable", "displayName": "Heizung Bad", "iconID": -1,
         "dataPoints": [{"uid": "f002", "name": "Current", "canRead": True, "canWrite": False, "canEvent": True},
                        {"uid": "f003", "name": "Set-Point", "canRead": True, "canWrite": True, "canEvent": True}]},
        # wie am echten X1: Befehle ohne Status und eine Jalousie, deren Position (noch) keinen Wert hat
        {"uid": "g001", "functionType": "de.gira.schema.functions.Trigger", "channelType": "de.gira.schema.channels.Trigger",
         "displayName": "Taster", "iconID": -1,
         "dataPoints": [{"uid": "g002", "name": "Trigger", "canRead": True, "canWrite": True, "canEvent": True}]},
        {"uid": "h001", "functionType": "de.gira.schema.functions.Covering", "channelType": "de.gira.schema.channels.BlindWithPos",
         "displayName": "Jalousie Ess", "iconID": -1,
         "dataPoints": [{"uid": "h002", "name": "Position", "canRead": True, "canWrite": True, "canEvent": True},
                        {"uid": "h003", "name": "Slat-Position", "canRead": True, "canWrite": True, "canEvent": True},
                        {"uid": "h004", "name": "Step-Up-Down", "canRead": True, "canWrite": True, "canEvent": True}]},
    ],
    "locations": [{"displayName": "Haus", "locationType": "Building", "iconID": -1, "functions": [], "locations": [
        {"displayName": "EG", "locationType": "Floor", "iconID": -1, "functions": [], "locations": [
            {"displayName": "Wohnzimmer", "locationType": "Room", "iconID": -1, "functions": ["a029"], "locations": []},
            {"displayName": "Küche", "locationType": "Room", "iconID": -1, "functions": ["b001", "c001"], "locations": []},
            {"displayName": "Schlafzimmer", "locationType": "Room", "iconID": -1, "functions": ["d003"], "locations": []}]},
        {"displayName": "Luftgüte", "locationType": "Floor", "iconID": -1, "functions": ["d001", "e001", "f001"], "locations": []},
        {"displayName": "Jalousie", "locationType": "Floor", "iconID": -1, "functions": ["g001", "h001"], "locations": []}]}],
}


def make_cert(cn="x1-test"):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30)).sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
            cert.fingerprint(hashes.SHA256()).hex())


class FakeX1:
    def __init__(self, tmp_path, version=3):
        self.version = version
        self.values = {"a02a": "1", "a02b": "20", "b002": "0", "c002": "11.5", "d002": "1792", "e002": "55.437", "f002": "19.54", "f003": "19.5",
                       "g002": "", "h002": "", "h003": "0", "h004": ""}
        self.tokens: set[str] = set()
        self.log: list[tuple[str, str, str]] = []  # (Methode, Pfad+Query, Authorization-Schema)
        self.cert_pem, key_pem, self.fingerprint = make_cert()
        (tmp_path / "x1.pem").write_bytes(self.cert_pem)
        (tmp_path / "x1.key").write_bytes(key_pem)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(tmp_path / "x1.pem", tmp_path / "x1.key")
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self): outer.handle(self, "GET")
            def do_PUT(self): outer.handle(self, "PUT")
            def do_POST(self): outer.handle(self, "POST")
            def do_DELETE(self): outer.handle(self, "DELETE")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown(); self.httpd.server_close()

    # ---- Protokoll ----
    def reply(self, h, status, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        h.send_response(status); h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(data))); h.end_headers(); h.wfile.write(data)

    def err(self, h, status, code, msg=""):
        self.reply(h, status, {"error": {"code": code, "message": msg or code}})

    def handle(self, h, method):
        u = urlparse(h.path)
        auth = h.headers.get("Authorization", "")
        self.log.append((method, h.path, auth.split(" ")[0]))
        m = re.match(r"^/api(?:/v(\d))?(/.*)?$", u.path)
        if not m:
            return self.err(h, 404, "resourceNotFound")
        ver, rest = m.group(1), (m.group(2) or "/")
        if ver and int(ver) != self.version:
            return self.err(h, 404, "resourceNotFound")
        length = int(h.headers.get("Content-Length") or 0)
        body = json.loads(h.rfile.read(length)) if length else None
        if method == "GET" and rest == "/":
            info = {"info": "GDS-REST-API", "version": str(self.version), "deviceName": "Test-X1",
                    "deviceType": "GIGSRVKX02", "deviceVersion": "4.0.348.0" if self.version == 3 else "2.4.415.0"}
            if self.version == 3:
                info["uidLength"] = 4
            return self.reply(h, 200, info)
        if method == "POST" and rest == "/clients":
            import base64
            ok = auth == "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
            if not ok or not body or "client" not in body:
                return self.err(h, 401, "invalidAuth") if not ok else self.err(h, 400, "missingContent")
            tok = secrets.token_hex(16)
            self.tokens.add(tok)
            return self.reply(h, 201, {"token": tok})
        # Token: v3 Bearer oder ?token=, v2 nur ?token= (v2 §2.3, v3 §2.3)
        tok = parse_qs(u.query).get("token", [None])[0]
        if self.version == 3 and auth.startswith("Bearer "):
            tok = auth[7:]
        if tok not in self.tokens:
            return self.err(h, 401 if self.version == 3 else 422, "invalidToken")
        dps = {d["uid"]: d for f in UICONFIG["functions"] for d in f["dataPoints"]}
        funcs = {f["uid"]: f for f in UICONFIG["functions"]}
        if method == "GET" and rest == "/uiconfig/uid":
            return self.reply(h, 200, {"uid": UICONFIG["uid"]})
        if method == "GET" and rest == "/uiconfig":
            return self.reply(h, 200, UICONFIG)
        vm = re.match(r"^/values/([a-z0-9]+)$", rest)
        if vm:
            uid = vm.group(1)
            if uid in funcs and method == "GET":  # Funktions-UID: Werte aller lesbaren Datenpunkte (v3 §6.1)
                return self.reply(h, 200, {"values": [{"uid": d["uid"], "value": self.values[d["uid"]]}
                                                      for d in funcs[uid]["dataPoints"] if d["canRead"]]})
            if uid not in dps:
                return self.err(h, 401, "invalidAuth")
            if method == "GET":
                if self.values[uid] == "":  # wie X1 Firmware 3.0: Einzelabruf ohne Wert -> 500
                    return self.err(h, 500, "generic", "Get value failed.")
                return self.reply(h, 200, {"values": [{"uid": uid, "value": self.values[uid]}]})
            if method == "PUT":
                if not dps[uid]["canWrite"]:
                    return self.err(h, 400, "operationNotSupported")
                self.values[uid] = str(body["value"])
                return self.reply(h, 200)
        self.err(h, 404, "resourceNotFound")

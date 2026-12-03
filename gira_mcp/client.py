"""Async-Client für die Gira IoT REST API (v3 bevorzugt, v2 als Fallback). Nur dokumentierte Aufrufe."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import socket
import ssl
from typing import Any

import httpx

from .channels import CHANNELS
from .config import UID_RE, Config

CHANNEL_PREFIX = "de.gira.schema.channels."
# Datenpunktnamen, die der X1 (Firmware 3.0) anders liefert als die Kanaltabelle der Doku (v3 §10.2)
DP_ALIASES = {"Current": "Temperature"}  # KNX.HeatingCooling*: Ist-Temperatur
TOKEN_RE = re.compile(r"(token=)[0-9A-Za-z]+|(Bearer )[0-9A-Za-z]+")


class GiraError(Exception):
    kind = "error"


class GiraConnectionError(GiraError):
    kind = "connection"


class GiraTlsError(GiraError):
    kind = "tls"


class GiraAuthError(GiraError):  # Benutzername/Passwort abgelehnt (invalidAuth bei der Registrierung)
    kind = "auth"


class GiraTokenError(GiraError):  # Token ungültig (invalidToken)
    kind = "token"


class GiraApiError(GiraError):
    kind = "api"

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"Gira-API {status} {code}: {message}")
        self.status, self.code = status, code


def scrub(text: str) -> str:
    """Entfernt Tokens aus Texten (v2 überträgt den Token in der URL)."""
    return TOKEN_RE.sub(lambda m: (m.group(1) or m.group(2)) + "***", text)


def _ssl_in_chain(exc: BaseException | None) -> bool:
    while exc is not None:
        if isinstance(exc, ssl.SSLError):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def _fetch_der(host: str, port: int, timeout: float) -> bytes:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    with socket.create_connection((host, port), timeout) as s, ctx.wrap_socket(s, server_hostname=host) as t:
        return t.getpeercert(binary_form=True)


def _trust_only(pem_or_file: dict) -> ssl.SSLContext:
    ctx = ssl.create_default_context(**pem_or_file)
    ctx.check_hostname = False  # X1-Zertifikat passt nicht zur IP; Vertrauen kommt vom gepinnten/hinterlegten Zertifikat
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    return ctx


async def build_ssl_context(cfg: Config) -> ssl.SSLContext:
    if cfg.ca_file:
        try:
            return _trust_only({"cafile": cfg.ca_file})
        except (OSError, ssl.SSLError) as e:
            raise GiraTlsError(f"Vertrauensdatei {cfg.ca_file} nicht lesbar: {e}") from None
    if cfg.fingerprint_sha256:
        try:
            der = await asyncio.to_thread(_fetch_der, cfg.host, cfg.port, cfg.timeout)
        except (OSError, ssl.SSLError) as e:
            raise GiraConnectionError(f"X1 {cfg.host}:{cfg.port} nicht erreichbar: {e}") from None
        got = hashlib.sha256(der).hexdigest()
        want = re.sub(r"[^0-9a-f]", "", cfg.fingerprint_sha256.lower())
        if got != want:
            raise GiraTlsError(f"Zertifikat-Fingerabdruck stimmt nicht (gefunden SHA-256 {got})")
        # Ab hier wird exakt dieses Zertifikat als einziger Vertrauensanker genutzt -> kein TOCTOU.
        return _trust_only({"cadata": ssl.DER_cert_to_PEM_cert(der)})
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # insecure_skip_verify (von config erzwungen explizit)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    return ctx


class GiraClient:
    def __init__(self, cfg: Config, http: httpx.AsyncClient | None = None):
        self.cfg = cfg
        self.api: int | None = None
        self.token: str | None = None
        self._http = http
        self._ui: dict | None = None
        self._lock = asyncio.Lock()

    # ---------- Transport ----------
    async def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            ctx = await build_ssl_context(self.cfg)
            self._http = httpx.AsyncClient(
                base_url=f"https://{self.cfg.host}:{self.cfg.port}", verify=ctx, timeout=self.cfg.timeout)
        return self._http

    async def aclose(self) -> None:
        if self._http:
            await self._http.aclose()
            self._http = None

    def _clean(self, text: str) -> str:
        for s in (self.token, self.cfg.password):
            if s:
                text = text.replace(s, "***")
        return scrub(text)

    async def _send(self, method: str, path: str, *, basic: bool = False, auth: bool = True,
                    body: Any = None, params: dict | None = None) -> httpx.Response:
        http = await self._client()
        headers, params = {}, dict(params or {})
        if basic:
            auth_ = httpx.BasicAuth(self.cfg.username, self.cfg.password)
        else:
            auth_ = None
            if auth and self.token:
                if self.api == 3:
                    headers["Authorization"] = f"Bearer {self.token}"
                else:  # v2 kennt nur den Query-Parameter (v2 §2.3)
                    params["token"] = self.token
        try:
            return await http.request(method, path, headers=headers, params=params or None, json=body, auth=auth_)
        except httpx.HTTPError as e:
            msg = self._clean(str(e) or type(e).__name__)
            if _ssl_in_chain(e):
                raise GiraTlsError(f"TLS-Fehler: {msg}") from None
            raise GiraConnectionError(f"X1 {self.cfg.host}:{self.cfg.port} nicht erreichbar: {msg}") from None

    @staticmethod
    def _error(r: httpx.Response) -> tuple[str, str]:
        try:
            e = r.json()["error"]
            return str(e.get("code", "unknown")), str(e.get("message", ""))
        except (ValueError, KeyError, TypeError, AttributeError):
            return "unknown", r.text[:200]

    async def _call(self, method: str, path: str, *, ok=(200, 201, 204), retry=True, **kw) -> Any:
        if self.api is None or (self.token is None and not kw.get("basic") and kw.get("auth", True)):
            await self.connect()
        r = await self._send(method, f"/api/v{self.api}{path}", **kw)
        if r.status_code in ok:
            return r.json() if r.content else None
        code, msg = self._error(r)
        if code == "invalidToken":  # v3: HTTP 401, v2: HTTP 422 (Fehlercode-Tabelle §2)
            if retry:
                self.token = None
                return await self._call(method, path, ok=ok, retry=False, **kw)
            raise GiraTokenError("Token ungültig und erneute Registrierung half nicht")
        if r.status_code == 423:
            raise GiraApiError(423, code, "Gerät ist gesperrt (z. B. nach Projekt-Download), später erneut versuchen")
        raise GiraApiError(r.status_code, code, self._clean(msg))

    # ---------- Verbindung ----------
    async def probe(self) -> dict:
        """Verfügbarkeitscheck ohne Anmeldung (v3 §3 / v2 §3). v3 zuerst, v2 nur bei 404 für v3."""
        for ver in (3, 2):
            r = await self._send("GET", f"/api/v{ver}/", auth=False)
            if r.status_code == 404 and ver == 3:
                continue  # v3 nachweislich nicht unterstützt (außerhalb des Versionsbereichs -> 404, v3 §2.2)
            try:
                info = r.json()
            except ValueError:
                info = {}
            if r.status_code != 200 or info.get("info") != "GDS-REST-API":
                raise GiraConnectionError(f"Unerwartete Antwort auf /api/v{ver}/ (HTTP {r.status_code}): kein Gira-Gerät?")
            self.api = ver
            return info
        raise GiraConnectionError("Weder API v3 noch v2 verfügbar")

    async def connect(self) -> None:
        async with self._lock:
            if self.api is None:
                await self.probe()
            if self.token is None:
                r = await self._send("POST", f"/api/v{self.api}/clients", basic=True, body={"client": self.cfg.client_id})
                if r.status_code == 201:
                    self.token = r.json()["token"]
                    return
                code, msg = self._error(r)
                if r.status_code == 401:
                    raise GiraAuthError("Anmeldung am X1 abgelehnt: Benutzername oder Passwort falsch")
                if r.status_code == 429:
                    raise GiraApiError(429, code, "zu viele fehlgeschlagene Anmeldungen, IP vorübergehend gesperrt")
                raise GiraApiError(r.status_code, code, self._clean(msg))

    async def status(self) -> dict:
        out: dict[str, Any] = {"reachable": False, "authenticated": False}
        try:
            info = await self.probe()
            out.update(reachable=True, api_version=info.get("version"), device_name=info.get("deviceName"),
                       device_type=info.get("deviceType"), firmware=info.get("deviceVersion"))
            await self.connect()
            out["authenticated"] = True
        except GiraError as e:
            out["error"] = {"kind": e.kind, "message": self._clean(str(e))}
        return out

    # ---------- UI-Konfiguration ----------
    async def ui(self) -> dict:
        """Funktionen/Datenpunkte/Räume; wird über die UI-Config-UID (§5.1) aktuell gehalten."""
        if self._ui:
            cur = (await self._call("GET", "/uiconfig/uid"))["uid"]
            if cur == self._ui["uid"]:
                return self._ui
        cfg = await self._call("GET", "/uiconfig", params={"expand": "dataPointFlags,locations"})
        rooms: dict[str, list[str]] = {}

        def walk(locs, path):
            for loc in locs or []:
                if not isinstance(loc, dict):
                    continue
                p = path + [loc.get("displayName") or ""]
                # Echter X1: Liste von UID-Strings; ältere Annahme/Simulator: Objekte mit "uid"
                for f in loc.get("functions") or []:
                    fuid = f.get("uid") if isinstance(f, dict) else f
                    if isinstance(fuid, str):
                        rooms.setdefault(fuid, p)
                walk(loc.get("locations"), p)

        walk(cfg.get("locations", []), [])
        funcs, dps = {}, {}
        for f in cfg.get("functions") or []:
            if not isinstance(f, dict) or not isinstance(f.get("uid"), str):
                continue
            ch = (f.get("channelType") or "").removeprefix(CHANNEL_PREFIX)
            f["room_path"] = rooms.get(f["uid"], [])
            funcs[f["uid"]] = f
            for d in f.get("dataPoints") or []:
                if not isinstance(d, dict) or not isinstance(d.get("uid"), str):
                    continue
                chdef, name = CHANNELS.get(ch, {}), d.get("name")
                d["type"], d["doc_ops"] = chdef.get(name, chdef.get(DP_ALIASES.get(name), (None, None)))
                dps[d["uid"]] = (f, d)
        self._ui = {"uid": cfg.get("uid"), "functions": funcs, "datapoints": dps}
        return self._ui

    # ---------- Werte ----------
    @staticmethod
    def check_uid(uid: str) -> str:
        if not isinstance(uid, str) or not UID_RE.match(uid):
            raise ValueError(f"Ungültige UID {uid!r} (erwartet z. B. 'a02b')")
        return uid

    async def get_value(self, uid: str) -> str | None:
        data = await self._call("GET", f"/values/{self.check_uid(uid)}")
        return next((v["value"] for v in data.get("values", []) if v.get("uid") == uid), None)

    async def get_values(self, uid: str) -> dict[str, str | None]:
        """Alle Werte zu einer UID; bei einer Funktions-UID die Werte ihrer Datenpunkte in einer Anfrage (§6.1)."""
        data = await self._call("GET", f"/values/{self.check_uid(uid)}") or {}
        return {v["uid"]: v.get("value") for v in data.get("values", []) if isinstance(v, dict) and isinstance(v.get("uid"), str)}

    async def set_value(self, uid: str, value: Any) -> None:
        await self._call("PUT", f"/values/{self.check_uid(uid)}", body={"value": value})

"""Lokale Konfiguration (TOML). Zugangsdaten bleiben in der Datei bzw. in GIRA_PASSWORD.

Die Datei wird von MCP-Server und App gemeinsam genutzt: der Server liest sie bei jeder Anfrage neu, wenn sie sich
geändert hat; die App schreibt sie (Rechte, Hauptschalter, Verbindung).
"""
from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

UID_RE = re.compile(r"^[a-z][a-z0-9]{1,15}$")  # Gira-UIDs: 4 Zeichen, Kleinbuchstaben/Ziffern (v3 §2.1)


def default_config() -> Path:
    """Windows-EXE: neben der gira-mcp.exe. macOS-App: in Application Support (nie im Bundle). Sonst im Projektordner."""
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            return Path.home() / "Library" / "Application Support" / "GiraMCP" / "config.toml"
        return Path(sys.executable).parent / "config.toml"
    return Path(__file__).resolve().parent.parent / "config.toml"


class ConfigError(Exception):
    pass


@dataclass
class Config:
    host: str
    username: str
    password: str = field(repr=False)
    port: int = 443
    client_id: str = "local.giramcp.mcp_server"
    timeout: float = 10.0
    ca_file: str | None = None
    fingerprint_sha256: str | None = None
    insecure_skip_verify: bool = False
    write_enabled: bool = False
    write_uids: frozenset[str] = frozenset()
    mcp_enabled: bool = True                       # Hauptschalter (App: „MCP an/aus“)
    hidden_functions: frozenset[str] = frozenset()  # für Claude unsichtbare Funktionen

    def connection_key(self) -> tuple:
        """Alles, was eine neue Verbindung zum X1 erfordert, wenn es sich ändert."""
        return (self.host, self.port, self.username, self.password, self.client_id, self.timeout,
                self.ca_file, self.fingerprint_sha256, self.insecure_skip_verify)


def config_path(path: str | os.PathLike | None = None) -> Path:
    return Path(path or os.environ.get("GIRA_MCP_CONFIG") or default_config()).expanduser().resolve()


def data_dir(path: str | os.PathLike | None = None) -> Path:
    """Ordner für Protokoll und Laufzeitdaten: neben der Konfigurationsdatei."""
    return config_path(path).parent


def load_raw(path: str | os.PathLike | None = None) -> dict[str, Any]:
    p = config_path(path)
    try:
        return tomllib.loads(p.read_text("utf-8-sig"))  # utf-8-sig: auch Dateien mit BOM (PowerShell 5.1) lesen
    except FileNotFoundError:
        raise ConfigError(f"Konfigurationsdatei nicht gefunden: {p} (siehe config.example.toml)") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"Konfigurationsdatei {p} ist kein gültiges TOML: {e}") from None


def from_raw(raw: dict[str, Any], p: Path) -> Config:
    x1, tls, wr = raw.get("x1", {}), raw.get("tls", {}), raw.get("write", {})
    mcp, access = raw.get("mcp", {}), raw.get("access", {})
    password = os.environ.get("GIRA_PASSWORD") or x1.get("password", "")
    for key, val in (("x1.host", x1.get("host")), ("x1.username", x1.get("username")), ("Passwort", password)):
        if not val:
            raise ConfigError(f"{key} fehlt in {p}")
    cfg = Config(
        host=x1["host"], username=x1["username"], password=password,
        port=int(x1.get("port", 443)), client_id=x1.get("client_id", Config.client_id),
        timeout=float(x1.get("timeout", 10)),
        ca_file=str(p.parent / tls["ca_file"]) if tls.get("ca_file") else None,
        fingerprint_sha256=tls.get("fingerprint_sha256") or None,
        insecure_skip_verify=bool(tls.get("insecure_skip_verify", False)),
        write_enabled=bool(wr.get("enabled", False)),
        write_uids=frozenset(wr.get("datapoints", [])),
        mcp_enabled=bool(mcp.get("enabled", True)),
        hidden_functions=frozenset(access.get("hidden", [])),
    )
    if not (cfg.ca_file or cfg.fingerprint_sha256 or cfg.insecure_skip_verify):
        raise ConfigError("TLS: [tls] ca_file, fingerprint_sha256 oder (nicht empfohlen) insecure_skip_verify = true setzen")
    bad = [u for u in (*cfg.write_uids, *cfg.hidden_functions) if not UID_RE.match(str(u))]
    if bad:
        raise ConfigError(f"write.datapoints bzw. access.hidden enthält ungültige UIDs: {bad}")
    return cfg


def load_config(path: str | os.PathLike | None = None) -> Config:
    p = config_path(path)
    raw = load_raw(p)
    if os.name == "posix" and p.stat().st_mode & 0o044:
        print(f"WARNUNG: {p} ist für andere Benutzer lesbar (chmod 600 empfohlen)", file=sys.stderr)
    return from_raw(raw, p)


# ---------- Schreiben (App) ----------
SECTION_ORDER = ("x1", "tls", "mcp", "write", "access")
HEADER = ("# Gira MCP – Konfiguration. Wird von der Gira-MCP-App gepflegt; Änderungen von Hand sind möglich.\n"
          "# Das Passwort kann stattdessen in der Umgebungsvariable GIRA_PASSWORD stehen (hat Vorrang).\n")


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        esc = v.replace("\\", "\\\\").replace('"', '\\"')
        esc = "".join(c if c >= " " or c == "\t" else f"\\u{ord(c):04x}" for c in esc)
        return f'"{esc}"'
    if isinstance(v, (list, tuple, set, frozenset)):
        items = sorted(v) if isinstance(v, (set, frozenset)) else list(v)
        return "[" + ", ".join(_toml_value(x) for x in items) + "]"
    raise TypeError(f"Typ {type(v).__name__} nicht für TOML unterstützt")


def dumps_raw(raw: dict[str, Any]) -> str:
    """Einfacher TOML-Schreiber für die flache Struktur dieser Konfiguration (Abschnitte mit Skalaren/Listen)."""
    out = [HEADER]
    keys = [k for k in SECTION_ORDER if k in raw] + sorted(k for k in raw if k not in SECTION_ORDER)
    for sec in keys:
        body = raw[sec]
        if not isinstance(body, dict):
            raise TypeError(f"Abschnitt {sec} muss eine Tabelle sein")
        out.append(f"\n[{sec}]\n")
        for k, v in body.items():
            if v is None:
                continue
            if not re.match(r"^[A-Za-z0-9_-]+$", k):
                raise ValueError(f"Ungültiger Schlüssel {k!r}")
            out.append(f"{k} = {_toml_value(v)}\n")
    return "".join(out)


def save_raw(raw: dict[str, Any], path: str | os.PathLike | None = None) -> Path:
    """Schreibt atomar (temporäre Datei + Ersetzen) als UTF-8 ohne BOM."""
    p = config_path(path)
    text = dumps_raw(raw)
    tomllib.loads(text)  # Selbstprüfung
    tmp = p.with_suffix(".toml.tmp")
    tmp.write_text(text, "utf-8")
    if os.name == "posix":
        tmp.chmod(0o600)  # enthält das Passwort
    os.replace(tmp, p)
    return p

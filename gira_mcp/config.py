"""Lokale Konfiguration (TOML). Zugangsdaten bleiben in der Datei bzw. in GIRA_PASSWORD."""
from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

UID_RE = re.compile(r"^[a-z][a-z0-9]{1,15}$")  # Gira-UIDs: 4 Zeichen, Kleinbuchstaben/Ziffern (v3 §2.1)
# Als .exe (PyInstaller): config.toml neben der gira-mcp.exe, sonst im Projektordner
DEFAULT_CONFIG = (Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent) / "config.toml"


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


def load_config(path: str | os.PathLike | None = None) -> Config:
    p = Path(path or os.environ.get("GIRA_MCP_CONFIG") or DEFAULT_CONFIG).expanduser()
    try:
        raw = tomllib.loads(p.read_text("utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"Konfigurationsdatei nicht gefunden: {p} (siehe config.example.toml)") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"Konfigurationsdatei {p} ist kein gültiges TOML: {e}") from None
    if os.name == "posix" and p.stat().st_mode & 0o044:
        print(f"WARNUNG: {p} ist für andere Benutzer lesbar (chmod 600 empfohlen)", file=sys.stderr)

    x1, tls, wr = raw.get("x1", {}), raw.get("tls", {}), raw.get("write", {})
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
    )
    if not (cfg.ca_file or cfg.fingerprint_sha256 or cfg.insecure_skip_verify):
        raise ConfigError("TLS: [tls] ca_file, fingerprint_sha256 oder (nicht empfohlen) insecure_skip_verify = true setzen")
    bad = [u for u in cfg.write_uids if not UID_RE.match(str(u))]
    if bad:
        raise ConfigError(f"write.datapoints enthält ungültige UIDs: {bad}")
    return cfg

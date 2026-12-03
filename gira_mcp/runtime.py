"""Gemeinsame Laufzeit von MCP-Server und App: Konfiguration neu laden, Aktivitätsprotokoll, laufende Server.

Alles liegt im Ordner der Konfigurationsdatei:
  activity.jsonl   eine Zeile pro Tool-Aufruf (wird bei ~2 MB nach activity.1.jsonl rotiert)
  servers/<pid>.json   je laufender MCP-Server-Prozess (Start, Client, letzte Aktivität)
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .config import Config, ConfigError, config_path, load_config

ACTIVITY = "activity.jsonl"
ACTIVITY_MAX_BYTES = 2_000_000
_lock = threading.Lock()


# ---------- Konfiguration mit automatischem Neuladen ----------
class LiveConfig:
    """Hält die aktuelle Konfiguration und lädt sie neu, sobald sich die Datei ändert.

    Ist die geänderte Datei fehlerhaft, bleibt die letzte gültige Konfiguration aktiv (`error` beschreibt das Problem).
    """

    def __init__(self, path: str | os.PathLike | None = None, cfg: Config | None = None):
        self.path = config_path(path)
        self.error: str | None = None
        self._mtime = self._stat()
        self.cfg = cfg or load_config(self.path)

    def _stat(self) -> float | None:
        try:
            st = self.path.stat()
            return st.st_mtime_ns + st.st_size
        except OSError:
            return None

    def refresh(self) -> bool:
        """True, wenn eine neue Konfiguration geladen wurde."""
        m = self._stat()
        if m is None or m == self._mtime:
            return False
        self._mtime = m
        try:
            self.cfg = load_config(self.path)
            self.error = None
            logging.info("Konfiguration neu geladen")
            return True
        except ConfigError as e:
            self.error = str(e)
            logging.warning("Konfiguration fehlerhaft, letzte gültige bleibt aktiv: %s", e)
            return False


# ---------- Aktivitätsprotokoll ----------
def activity_path(base: Path) -> Path:
    return base / ACTIVITY


def log_activity(base: Path, entry: dict[str, Any]) -> None:
    entry = {"ts": round(time.time(), 3), "pid": os.getpid(), **entry}
    line = json.dumps(entry, ensure_ascii=False, default=str) + "\n"
    p = activity_path(base)
    try:
        with _lock:
            if p.exists() and p.stat().st_size > ACTIVITY_MAX_BYTES:
                os.replace(p, base / "activity.1.jsonl")
            with open(p, "a", encoding="utf-8") as fh:
                fh.write(line)
    except OSError as e:  # Protokoll darf den Server nie stören
        logging.debug("Aktivitätsprotokoll nicht schreibbar: %s", e)


def read_activity(base: Path, limit: int = 300) -> list[dict[str, Any]]:
    p = activity_path(base)
    try:
        with open(p, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 400_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines[-limit:]:
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def summarize(args: dict[str, Any]) -> str:
    """Kurze Darstellung der Tool-Argumente fürs Protokoll (keine Geheimnisse möglich: Tools nehmen keine entgegen)."""
    parts = []
    for k, v in args.items():
        if v is None or k == "ctx":
            continue
        s = json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else repr(v)
        parts.append(f"{k}={s[:60]}")
    return ", ".join(parts)


# ---------- laufende Server ----------
def servers_dir(base: Path) -> Path:
    return base / "servers"


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Heartbeat:
    """Meldet diesen Server-Prozess für die App an (servers/<pid>.json)."""

    def __init__(self, base: Path):
        self.file = servers_dir(base) / f"{os.getpid()}.json"
        self.info: dict[str, Any] = {"pid": os.getpid(), "started": round(time.time(), 3), "client": None,
                                     "last_call": None, "calls": 0, "exe": sys.executable}
        self._last_write = 0.0

    def touch(self, client: str | None = None, called: bool = False) -> None:
        if client:
            self.info["client"] = client
        if called:
            self.info["calls"] += 1
            self.info["last_call"] = round(time.time(), 3)
        now = time.time()
        if called or now - self._last_write > 30:
            self._write()
            self._last_write = now

    def _write(self) -> None:
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            self.file.write_text(json.dumps(self.info), "utf-8")
        except OSError:
            pass

    def remove(self) -> None:
        try:
            self.file.unlink()
        except OSError:
            pass


def list_servers(base: Path) -> list[dict[str, Any]]:
    out = []
    d = servers_dir(base)
    if not d.exists():
        return out
    for f in d.glob("*.json"):
        try:
            info = json.loads(f.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if pid_alive(int(info.get("pid", -1))):
            out.append(info)
        else:
            try:
                f.unlink()
            except OSError:
                pass
    return sorted(out, key=lambda i: i.get("started") or 0)

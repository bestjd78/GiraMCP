"""macOS-App: Rollen-Erkennung, Konfigurationspfad, Claude-Eintrag und Autostart (laufen auf jedem System)."""
import json
import os
import plistlib
import sys
from pathlib import Path

import pytest

import gira_exe
from gira_mcp import app as appmod
from gira_mcp.config import default_config, save_raw


@pytest.fixture
def frozen_mac(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Gira MCP.app" / "Contents" / "MacOS" / "gira-mcp"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


def test_mac_roles(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert gira_exe._is_app_start([])                              # Finder: kein Argument
    assert gira_exe._is_app_start(["/x/config.toml", "--no-window"])
    assert gira_exe._is_app_start(["--app", "/x/config.toml"])
    assert not gira_exe._is_app_start(["--server", "/x/config.toml"])


def test_mac_config_outside_bundle(frozen_mac):
    assert default_config() == frozen_mac / "Library" / "Application Support" / "GiraMCP" / "config.toml"


def test_mac_claude_entry_and_autostart(frozen_mac, monkeypatch):
    claude = frozen_mac / "claude_desktop_config.json"
    monkeypatch.setattr(appmod, "claude_config_files", lambda: [claude])
    cfg = frozen_mac / "config.toml"
    backend = appmod.Backend(cfg)
    assert backend.register_claude()[0]["current"]
    entry = json.loads(claude.read_text("utf-8"))["mcpServers"]["gira-x1"]
    assert entry == {"command": sys.executable, "args": ["--server", str(cfg.resolve())]}

    appmod.set_autostart(True, cfg)
    agent = frozen_mac / "Library" / "LaunchAgents" / "local.giramcp.app.plist"
    assert plistlib.loads(agent.read_bytes())["ProgramArguments"] == [sys.executable, "--app", str(cfg), "--no-window"]


def test_mac_translocated_app_is_not_registered(frozen_mac, monkeypatch):
    monkeypatch.setattr(sys, "executable", "/private/var/folders/x/AppTranslocation/ABC/d/Gira MCP.app/Contents/MacOS/gira-mcp")
    with pytest.raises(ValueError, match="Programme"):
        appmod.Backend(frozen_mac / "config.toml").register_claude()


@pytest.mark.skipif(os.name != "posix", reason="Dateirechte nur unter POSIX")
def test_saved_config_is_private(tmp_path):
    p = save_raw({"x1": {"password": "geheim"}}, tmp_path / "config.toml")
    assert p.stat().st_mode & 0o077 == 0

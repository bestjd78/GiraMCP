"""Startet die gebaute EXE als MCP-Server (stdio) und prüft, ob die Tools aufgelistet werden.

Aufruf:  python tests/smoke_exe.py dist\\gira-mcp.exe
         python tests/smoke_exe.py "dist/Gira MCP.app/Contents/MacOS/gira-mcp" --server
Kein X1 nötig: das Auflisten der Tools berührt das Gerät nicht.
"""
import asyncio
import sys
import tempfile
from pathlib import Path

from mcp import Client, StdioServerParameters

EXPECTED = {"gira_status", "gira_list_functions", "gira_get_datapoints", "gira_read_value", "gira_read_values",
            "gira_diagnose", "gira_write_value", "gira_set"}


async def main(exe: str, *extra: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Path(tmp) / "config.toml"
        cfg.write_text('[x1]\nhost="127.0.0.1"\nusername="smoke"\npassword="smoke"\n[tls]\ninsecure_skip_verify=true\n', "utf-8")
        params = StdioServerParameters(command=str(Path(exe).resolve()), args=[*extra, str(cfg)])
        async with Client(params) as c:
            names = {t.name for t in (await c.list_tools()).tools}
    assert names == EXPECTED, f"unerwartete Tools: {sorted(names)}"
    print("EXE ok, Tools:", ", ".join(sorted(names)))


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(*sys.argv[1:]), timeout=90))

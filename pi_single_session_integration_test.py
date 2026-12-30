"""End-to-end test: tmux launches Pi with its own bound stdio MCP server."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import time

import pytest

from tmux_mcp import tmux_lib


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")
def test_split_agent_connects_to_bound_server(monkeypatch, tmp_path):
    socket = f"tmux-mcp-test-pi-{os.getpid()}"
    output = tmp_path / "result.json"
    fake_pi = tmp_path / "pi"
    fake_pi.write_text("""#!/usr/bin/env python3
import asyncio
import json
import os
import sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    path = sys.argv[sys.argv.index('--mcp-config') + 1]
    config = json.load(open(path))
    server = config['mcpServers']['tmux']
    params = StdioServerParameters(command=server['command'], args=server['args'])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            result = await session.call_tool('get_last_lines', {})
            with open(os.environ['TEST_PI_RESULT'], 'w') as f:
                json.dump({'mode': os.environ.get('PI_MCP_CONFIG_MODE'),
                           'tools': [t.model_dump() for t in tools.tools],
                           'result': result.model_dump()}, f)

asyncio.run(main())
""")
    fake_pi.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("TEST_PI_RESULT", str(output))
    monkeypatch.setenv("TMUX_MCP_SOCKET", socket)
    monkeypatch.setenv("TMUX_MCP_CONFIG_FILE", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("TMUX_MCP_PERMISSIONS_FILE", str(tmp_path / "permissions.json"))
    (tmp_path / "permissions.json").write_text(
        '{"version": 1, "defaultMode": "execute", "sessions": {}}'
    )
    try:
        assert tmux_lib.create_tmux_session("green", with_agent=True, agent="pi",
                                            single_session=True)
        deadline = time.monotonic() + 15
        while not output.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert output.exists(), "Pi did not connect to the bound server"
        data = json.loads(output.read_text())
        assert data["mode"] == "exclusive"
        assert len(data["tools"]) == 6
        for tool in data["tools"]:
            assert "session_name" not in tool["inputSchema"].get("properties", {})
            assert "session_name" not in tool["description"]
        assert not data["result"]["isError"]
    finally:
        subprocess.run(["tmux", "-L", socket, "kill-server"], capture_output=True)

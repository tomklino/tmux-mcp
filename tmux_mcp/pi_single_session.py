"""Launch Pi with a private, session-bound MCP adapter configuration."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True)
    parser.add_argument("--socket", required=True)
    parser.add_argument("--pane", required=True)
    parser.add_argument("--prompt", required=True)
    args = parser.parse_args()

    # The config lives for the lifetime of Pi, including adapter reconnects.
    # Neither global nor project files are modified or merged by the adapter.
    with tempfile.TemporaryDirectory(prefix="tmux-mcp-pi-") as directory:
        config_path = Path(directory) / "mcp.json"
        fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as config_file:
            json.dump({
                "mcpServers": {
                    "tmux": {
                        "command": sys.executable,
                        "args": ["-m", "tmux_mcp.tmux_mcp", "--session", args.session,
                                 "--socket", args.socket, "--pane", args.pane],
                        "lifecycle": "keep-alive",
                    }
                }
            }, config_file)
        env = os.environ.copy()
        env["PI_MCP_CONFIG_MODE"] = "exclusive"
        result = subprocess.run([
            "pi", "--exclude-tools", "bash", "--mcp-config", str(config_path),
            "--append-system-prompt", args.prompt,
        ], env=env, check=False)
        return result.returncode


if __name__ == "__main__":
    sys.exit(main())

"""Tests for the per-Pi single-session MCP configuration."""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tmux_mcp import pi_single_session, tmux_cli


def test_wrapper_config_is_private_scoped_and_removed(monkeypatch):
    observed = {}

    def run(cmd, env, check):
        config_path = Path(cmd[cmd.index("--mcp-config") + 1])
        observed["path"] = config_path
        observed["config"] = json.loads(config_path.read_text())
        observed["mode"] = config_path.stat().st_mode & 0o777
        observed["env"] = env
        observed["cmd"] = cmd
        return MagicMock(returncode=3)

    monkeypatch.setattr(pi_single_session.subprocess, "run", run)
    monkeypatch.setattr(sys, "argv", ["wrapper", "--session", "green", "--socket", "sock",
                                     "--pane", "%5", "--prompt", "shared terminal"])
    assert pi_single_session.main() == 3
    assert not observed["path"].exists()
    assert observed["mode"] & 0o077 == 0
    assert observed["env"]["PI_MCP_CONFIG_MODE"] == "exclusive"
    server = observed["config"]["mcpServers"]["tmux"]
    assert server == {
        "command": sys.executable,
        "args": ["-m", "tmux_mcp.tmux_mcp", "--session", "green",
                 "--socket", "sock", "--pane", "%5"],
        "lifecycle": "keep-alive",
    }
    assert observed["cmd"][:3] == ["pi", "--exclude-tools", "bash"]
    assert observed["cmd"][-2:] == ["--append-system-prompt", "shared terminal"]


def test_cli_single_session_passes_mode(monkeypatch):
    monkeypatch.setattr(tmux_cli.config, "session_defaults", lambda: {})
    monkeypatch.setattr(tmux_cli.shutil, "which", lambda _: "/usr/bin/pi")
    monkeypatch.setattr(tmux_cli.subprocess, "run",
                        lambda *a, **k: MagicMock(returncode=0, stdout="--mcp-config"))
    create = MagicMock(return_value="sock")
    monkeypatch.setattr(tmux_cli.tmux_lib, "create_tmux_session", create)
    monkeypatch.setattr(tmux_cli.config, "should_prompt_setup_pi_mcp",
                        MagicMock(side_effect=AssertionError("should not prompt")))
    args = MagicMock(session_name="green", record=False, experimental_scroll_popup=False,
                     with_agent="pi", single_session=True)
    tmux_cli.cmd_new(args)
    assert create.call_args.kwargs["single_session"] is True
    assert create.call_args.kwargs["agent"] == "pi"


@pytest.mark.parametrize("agent", [None, "claude", "other"])
def test_cli_rejects_single_session_without_pi(monkeypatch, agent):
    monkeypatch.setattr(tmux_cli.config, "session_defaults", lambda: {})
    create = MagicMock()
    monkeypatch.setattr(tmux_cli.tmux_lib, "create_tmux_session", create)
    args = MagicMock(session_name="green", record=False, experimental_scroll_popup=False,
                     with_agent=agent, single_session=True)
    with pytest.raises(SystemExit) as exc:
        tmux_cli.cmd_new(args)
    assert exc.value.code == 2
    create.assert_not_called()


def test_cli_parser_accepts_single_session(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["tmux-cli", "new", "green", "--with-agent", "pi",
                                     "--single-session"])
    monkeypatch.setattr(tmux_cli, "_require_tmux", lambda: None)
    handler = MagicMock()
    monkeypatch.setattr(tmux_cli, "cmd_new", handler)
    tmux_cli.main()
    args = handler.call_args.args[0]
    assert args.session_name == "green"
    assert args.with_agent == "pi"
    assert args.single_session is True


def test_cli_rejects_missing_adapter(monkeypatch):
    monkeypatch.setattr(tmux_cli.config, "session_defaults", lambda: {})
    monkeypatch.setattr(tmux_cli.shutil, "which", lambda _: "/usr/bin/pi")
    monkeypatch.setattr(tmux_cli.subprocess, "run",
                        lambda *a, **k: MagicMock(returncode=0, stdout="Pi without adapter"))
    args = MagicMock(session_name="green", record=False, experimental_scroll_popup=False,
                     with_agent="pi", single_session=True)
    with pytest.raises(SystemExit) as exc:
        tmux_cli.cmd_new(args)
    assert exc.value.code == 1

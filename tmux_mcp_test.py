"""Regression tests exercising the registered MCP tools, not just helpers."""

import asyncio
import shutil
import subprocess
from threading import Event, get_ident
from unittest.mock import MagicMock

import pytest

from tmux_mcp import permissions, tmux_lib, tmux_mcp


# /tmp/test.txt from the reported timeout: embedded so tests are self-contained.
RECORDED_TERMINAL = (
    "·(default) ansible __> .venv/bin/python -m pip install -r requirements.txt "
    "> /tmp/katavti-ansible-pip.log 2>&1; printf 'pip exit: %s\n"
    "' 0; tail -n 20 /t\n"
    "mp/katavti-ansible-pip.log\n"
)


@pytest.fixture
def allowed(monkeypatch):
    check = MagicMock()
    monkeypatch.setattr(permissions, "assert_allowed", check)
    return check


@pytest.mark.parametrize("tool_name", ["execute_command", "wait_for_completion"])
def test_get_last_lines_responds_while_command_waits(monkeypatch, allowed, tool_name):
    started, release, finished = Event(), Event(), Event()

    def blocking_wait(*args, **kwargs):
        started.set()
        # Safety bound: the old synchronous implementation blocks the event loop,
        # so the coroutine below cannot release us. Never hang the test runner.
        release.wait(timeout=1.0)
        finished.set()
        return tmux_lib.CommandOutput("", "", "", "timeout")

    monkeypatch.setattr(tmux_lib, "execute_in_terminal", blocking_wait)
    monkeypatch.setattr(tmux_lib, "wait_for_command_completion", blocking_wait)
    monkeypatch.setattr(tmux_lib, "resolve_target", lambda _: ("test", "%0"))
    monkeypatch.setattr(tmux_lib, "_capture_pane", lambda *_: RECORDED_TERMINAL)

    async def scenario():
        arguments = {"session_name": "green", "timeout": 240.0}
        if tool_name == "execute_command":
            arguments.update(command="long command", prompt_verify_string="ansible __>")
        waiter = asyncio.create_task(tmux_mcp.mcp.call_tool(tool_name, arguments))
        try:
            assert await asyncio.to_thread(started.wait, 2.0), "waiter never started"
            result = await asyncio.wait_for(
                tmux_mcp.mcp.call_tool(
                    "get_last_lines", {"session_name": "green", "lines": 20}
                ),
                timeout=0.5,
            )
            assert result[1] == {"result": RECORDED_TERMINAL.rstrip("\n")}
            assert not finished.is_set(), (
                "get_last_lines was starved until the blocking command waiter finished"
            )
            # A client timeout cancels its request, not the running shell command.
            # Subsequent reads must still work while the worker finishes waiting.
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            result = await asyncio.wait_for(
                tmux_mcp.mcp.call_tool(
                    "get_last_lines", {"session_name": "green", "lines": 20}
                ),
                timeout=0.5,
            )
            assert result[1] == {"result": RECORDED_TERMINAL.rstrip("\n")}
            assert not finished.is_set(), "cancelled waiter still starved reads"
        finally:
            release.set()
            await asyncio.gather(waiter, return_exceptions=True)

    asyncio.run(scenario())
    allowed.assert_any_call("green", "get_last_lines")


@pytest.mark.parametrize(
    "tool_name, helper, arguments, helper_result",
    [
        ("get_last_lines", "get_n_last_lines", {}, "output"),
        ("get_last_command_output", "get_last_command", {}, None),
        ("send_command", "send_to_terminal", {"command": "ls"}, True),
        ("send_interrupt", "send_interrupt", {}, None),
        ("execute_command", "execute_in_terminal", {"command": "ls"}, ""),
        ("wait_for_completion", "wait_for_command_completion", {}, None),
    ],
)
def test_registered_tools_run_blocking_helpers_off_event_loop(
    monkeypatch, allowed, tool_name, helper, arguments, helper_result
):
    helper_threads = []

    def record_thread(*args, **kwargs):
        helper_threads.append(get_ident())
        return helper_result

    monkeypatch.setattr(tmux_lib, helper, record_thread)

    async def scenario():
        event_loop_thread = get_ident()
        await tmux_mcp.mcp.call_tool(tool_name, {"session_name": "green", **arguments})
        assert len(helper_threads) == 1
        assert helper_threads[0] != event_loop_thread, (
            f"{tool_name} ran blocking tmux code on the MCP event-loop thread"
        )

    asyncio.run(scenario())
    allowed.assert_called_once_with("green", tool_name)


@pytest.mark.parametrize(
    "tool_name, helper, arguments",
    [
        ("get_last_lines", "get_n_last_lines", {}),
        ("get_last_command_output", "get_last_command", {}),
        ("send_command", "send_to_terminal", {"command": "ls"}),
        ("send_interrupt", "send_interrupt", {}),
        ("execute_command", "execute_in_terminal", {"command": "ls"}),
        ("wait_for_completion", "wait_for_command_completion", {}),
    ],
)
def test_registered_tools_still_check_permissions(
    monkeypatch, tmp_path, tool_name, helper, arguments
):
    permissions_path = tmp_path / "permissions.json"
    permissions_path.write_text(
        '{"version": 1, "defaultMode": "deny", "sessions": {}}'
    )
    monkeypatch.setenv("TMUX_MCP_PERMISSIONS_FILE", str(permissions_path))
    helper_mock = MagicMock(side_effect=AssertionError("denied tool reached tmux"))
    monkeypatch.setattr(tmux_lib, helper, helper_mock)

    async def scenario():
        # FastMCP wraps PermissionError as ToolError for protocol clients.
        from mcp.server.fastmcp.exceptions import ToolError

        with pytest.raises(ToolError, match="permission denied"):
            await tmux_mcp.mcp.call_tool(tool_name, {"session_name": "green", **arguments})

    asyncio.run(scenario())
    helper_mock.assert_not_called()


@pytest.mark.parametrize(
    "tool_name, helper, arguments, helper_result",
    [
        ("get_last_lines", "get_n_last_lines", {}, "output"),
        ("get_last_command_output", "get_last_command", {}, None),
        ("send_command", "send_to_terminal", {"command": "ls"}, True),
        ("send_interrupt", "send_interrupt", {}, None),
        ("execute_command", "execute_in_terminal", {"command": "ls"}, ""),
        ("wait_for_completion", "wait_for_command_completion", {}, None),
    ],
)
def test_bound_tools_schema_and_routing(monkeypatch, allowed, tool_name, helper,
                                        arguments, helper_result):
    calls = []

    def record(*args, **kwargs):
        calls.append((args, kwargs, tmux_lib._bound_target.get(), get_ident()))
        return helper_result

    monkeypatch.setattr(tmux_lib, helper, record)
    server = tmux_mcp.create_single_session_server("green", "custom", "%2")

    async def scenario():
        tools = {tool.name: tool for tool in await server.list_tools()}
        tool = tools[tool_name]
        assert "session_name" not in tool.inputSchema.get("properties", {})
        assert "pane_id" not in tool.inputSchema.get("properties", {})
        assert "session_name" not in tool.description
        loop_thread = get_ident()
        await server.call_tool(tool_name, arguments)
        assert calls[0][0][0] == "green"
        assert calls[0][2] == ("green", "custom", "%2")
        assert calls[0][3] != loop_thread

    asyncio.run(scenario())
    allowed.assert_called_once_with("green", tool_name)
    assert tmux_lib._bound_target.get() is None


def test_bound_tools_retain_permissions(monkeypatch, tmp_path):
    path = tmp_path / "permissions.json"
    path.write_text('{"version": 1, "defaultMode": "deny", "sessions": {}}')
    monkeypatch.setenv("TMUX_MCP_PERMISSIONS_FILE", str(path))
    helper = MagicMock()
    monkeypatch.setattr(tmux_lib, "get_n_last_lines", helper)
    server = tmux_mcp.create_single_session_server("green")

    async def scenario():
        from mcp.server.fastmcp.exceptions import ToolError
        with pytest.raises(ToolError, match="permission denied"):
            await server.call_tool("get_last_lines", {})

    asyncio.run(scenario())
    helper.assert_not_called()


def test_bound_target_resolves_socket_and_validates_pane(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return MagicMock(returncode=0, stdout="%2\n%3\n")

    monkeypatch.setattr(tmux_lib.subprocess, "run", run)
    token = tmux_lib._bound_target.set(("green", "custom", "%2"))
    try:
        assert tmux_lib.resolve_target("green") == ("custom", "%2")
        with pytest.raises(ValueError, match="bound session"):
            tmux_lib.resolve_target("other")
        assert calls[0] == ["tmux", "-L", "custom", "has-session", "-t", "=green"]
        assert calls[1][:6] == ["tmux", "-L", "custom", "list-panes", "-s", "-t"]
    finally:
        tmux_lib._bound_target.reset(token)


def test_bound_target_rejects_pane_outside_session(monkeypatch):
    monkeypatch.setattr(tmux_lib.subprocess, "run",
                        lambda *a, **k: MagicMock(returncode=0, stdout="%3\n"))
    monkeypatch.setattr(tmux_lib, "resolve_socket", lambda _: "custom")
    token = tmux_lib._bound_target.set(("green", None, "%2"))
    try:
        with pytest.raises(ValueError, match="not in session"):
            tmux_lib.resolve_target("green")
    finally:
        tmux_lib._bound_target.reset(token)


def test_main_settings_precedence(monkeypatch):
    monkeypatch.setattr(tmux_mcp.config, "single_session_settings",
                        lambda: {"session": "configured", "socket": "old", "pane": "%1"})
    create = MagicMock()
    monkeypatch.setattr(tmux_mcp, "create_single_session_server", create)
    monkeypatch.setattr("sys.argv", ["tmux-mcp-server", "--session", "green",
                                      "--socket", "new", "--pane", "%2"])
    tmux_mcp.main()
    create.assert_called_once_with(session="green", socket="new", pane="%2")
    create.return_value.run.assert_called_once()


def test_main_multi_session_overrides_config(monkeypatch):
    monkeypatch.setattr("sys.argv", ["tmux-mcp-server", "--multi-session"])
    run = MagicMock()
    monkeypatch.setattr(tmux_mcp.mcp, "run", run)
    monkeypatch.setattr(tmux_mcp.config, "single_session_settings",
                        MagicMock(side_effect=AssertionError("should not load config")))
    tmux_mcp.main()
    run.assert_called_once()


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")
def test_single_session_real_tmux_socket_and_pane(monkeypatch, allowed, tmp_path):
    socket = str(tmp_path / "server.sock")
    subprocess.run(["tmux", "-S", socket, "new-session", "-d", "-s", "green"], check=True)
    try:
        pane = subprocess.check_output(
            ["tmux", "-S", socket, "list-panes", "-s", "-t", "=green", "-F", "#{pane_id}"],
            text=True,
        ).strip()
        # -L accepts a socket name, not a path. Point the server at a named socket
        # by substituting -S for -L for this isolated integration test.
        real_run = subprocess.run

        def run(args, **kwargs):
            if args[:3] == ["tmux", "-L", socket]:
                args = ["tmux", "-S", socket, *args[3:]]
            return real_run(args, **kwargs)

        monkeypatch.setattr(tmux_lib.subprocess, "run", run)
        server = tmux_mcp.create_single_session_server("green", socket, pane)

        async def scenario():
            await server.call_tool("send_command", {"command": "single-session-marker"})
            output = await server.call_tool("get_last_lines", {"lines": 30})
            assert "single-session-marker" in output[1]["result"]

        asyncio.run(scenario())
        allowed.assert_any_call("green", "send_command")
        allowed.assert_any_call("green", "get_last_lines")
    finally:
        subprocess.run(["tmux", "-S", socket, "kill-server"], check=False)


def test_single_session_config_and_cli_overrides(monkeypatch, tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text('singleSession:\n  session: green\n  socket: custom\n  pane: "%2"\n')
    monkeypatch.setenv("TMUX_MCP_CONFIG_FILE", str(path))
    create = MagicMock()
    monkeypatch.setattr(tmux_mcp, "create_single_session_server", create)
    monkeypatch.setattr("sys.argv", ["tmux-mcp-server", "--pane", "%3"])
    tmux_mcp.main()
    create.assert_called_once_with(session="green", socket="custom", pane="%3")


@pytest.mark.parametrize("content", [
    "singleSession: green", "singleSession: {socket: foo}",
    "singleSession: {session: 12}", "singleSession: {session: green, extra: value}",
    "singleSession: [", "[]",
])
def test_invalid_single_session_config(monkeypatch, tmp_path, content):
    path = tmp_path / "config.yaml"
    path.write_text(content)
    monkeypatch.setenv("TMUX_MCP_CONFIG_FILE", str(path))
    with pytest.raises(ValueError):
        tmux_mcp.config.single_session_settings()


def test_socket_or_pane_requires_session(monkeypatch):
    monkeypatch.setattr(tmux_mcp.config, "single_session_settings", lambda: {})
    monkeypatch.setattr("sys.argv", ["tmux-mcp-server", "--pane", "%1"])
    with pytest.raises(SystemExit) as exc:
        tmux_mcp.main()
    assert exc.value.code == 2


@pytest.mark.parametrize("settings", [
    {"session": ""}, {"session": "green", "pane": "green:0"},
    {"session": "green", "socket": ""},
])
def test_invalid_bound_target(settings):
    with pytest.raises(ValueError):
        tmux_mcp.create_single_session_server(**settings)

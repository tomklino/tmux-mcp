#!/usr/bin/env python3
"""
MCP server for interacting with tmux sessions.
Provides tools to read terminal output and execute commands in tmux sessions.
"""

import argparse
import asyncio
import inspect
import re
from functools import wraps

from mcp.server.fastmcp import FastMCP

from tmux_mcp import config, tmux_lib

from tmux_mcp import permissions

mcp = FastMCP("tmux")


def _threaded_tool(fn):
    """Register blocking tools without blocking FastMCP's event loop.

    FastMCP invokes synchronous tools inline. A long command waiter would
    prevent reads (and client cancellation messages) from being processed.
    Keep the Python API synchronous, but register an async worker wrapper.
    wraps preserves the signature, annotations and documentation for MCP.
    """
    @wraps(fn)
    async def run(*args, **kwargs):
        return await asyncio.to_thread(fn, *args, **kwargs)

    mcp.tool()(run)
    return fn


@_threaded_tool
def get_last_lines(session_name: str, lines: int = 10) -> str:
    """
    Get the last N lines from a tmux terminal session.
    Use this to check the current state of the terminal, see command output,
    or verify what's currently displayed on screen.
    Args:
        session_name: Name of the tmux session to read from
        lines: Number of lines to return (default: 10)
    Returns:
        The last N non-empty lines from the terminal
    """
    permissions.assert_allowed(session_name, "get_last_lines")
    return tmux_lib.get_n_last_lines(session_name, lines)


@_threaded_tool
def send_command(
    session_name: str, command: str, prompt_verify_string: str | None = None
) -> str:
    """
    Send a command to the terminal without executing it.
    Use this for risky commands or when the user asks to only send the
    command. This allows the user to review the command and execute it
    by themselves.
    Args:
        session_name: Name of the tmux session
        command: Command text to send (will NOT have newline appended)
        prompt_verify_string: If provided, only send if the current prompt
            contains this string. Useful to ensure the terminal is ready.
    Returns:
        "sent" if command was sent, "prompt_mismatch" if verification failed
    """
    permissions.assert_allowed(session_name, "send_command")
    success = tmux_lib.send_to_terminal(session_name, command, prompt_verify_string)
    return "sent" if success else "prompt_mismatch"


@_threaded_tool
def send_interrupt(session_name: str) -> str:
    """
    Send CTRL+C interrupt to the terminal.
    Use this to cancel a running command or break out of an interactive prompt.
    Args:
        session_name: Name of the tmux session
    Returns:
        "sent" when the interrupt was sent
    """
    permissions.assert_allowed(session_name, "send_interrupt")
    tmux_lib.send_interrupt(session_name)
    return "sent"


@_threaded_tool
def execute_command(
    session_name: str,
    command: str,
    sync: bool = True,
    timeout: float = 30.0,
    prompt_verify_string: str | None = None,
) -> dict:
    """
    Execute a command in the terminal and wait for it to complete.
    Use this for commands where you need to see the output before proceeding.
    The function waits until a new prompt appears, indicating the command
    has finished.
    Args:
        session_name: Name of the tmux session
        command: Command to execute (newline will be appended automatically)
        timeout: Maximum seconds to wait for completion (default: 30)
        prompt_verify_string: If provided, only execute if the current prompt
            contains this string. Useful to ensure you're targeting the correct cluster.
    Returns:
        Dictionary with 'prompt', 'command', 'output', and 'status' keys.
        Status is "free" if completed, "interactive" if an interactive program
        was detected, "timeout" if the command didn't complete within the timeout
        period, or "prompt_mismatch" if prompt verification failed.
    """
    permissions.assert_allowed(session_name, "execute_command")
    try:
        result = tmux_lib.execute_in_terminal(
            session_name,
            command,
            prompt_verify_string=prompt_verify_string,
            sync=sync,
            timeout=timeout,
        )
        if result is None:
            return {"prompt": "", "command": "", "output": "", "status": "timeout"}
        if isinstance(result, str):
            return {"prompt": "", "command": "", "output": result, "status": "free"}
        return {
            "prompt": result.prompt,
            "command": result.command,
            "output": result.output,
            "status": result.status,
        }
    except tmux_lib.PromptVerificationError:
        return {"prompt": "", "command": "", "output": "", "status": "prompt_mismatch"}


@_threaded_tool
def wait_for_completion(session_name: str, timeout: float = 30.0) -> dict:
    """
    Wait for a previously sent command to complete.
    Use this after send_command or after execute_command times out - when you need
    to wait for the command to finish and retrieve its output. Polls the terminal
    until a new empty prompt appears.
    Args:
        session_name: Name of the tmux session
        timeout: Maximum seconds to wait for completion (default: 30)
    Returns:
        Dictionary with 'prompt', 'command', 'output', and 'status' keys.
        Status is "free" if completed, "interactive" if an interactive program
        (e.g., less, vim, nano) was detected, or "timeout" if the command didn't
        complete within the timeout period.
    """
    permissions.assert_allowed(session_name, "wait_for_completion")
    result = tmux_lib.wait_for_command_completion(session_name, timeout)
    if result is None:
        return {"prompt": "", "command": "", "output": "", "status": "timeout"}
    return {
        "prompt": result.prompt,
        "command": result.command,
        "output": result.output,
        "status": result.status,
    }


@_threaded_tool
def get_last_command_output(session_name: str) -> dict:
    """
    Extract the last command and its output from the terminal.
    Use this to get structured information about what command was run
    and what output it produced.
    Args:
        session_name: Name of the tmux session
    Returns:
        Dictionary with 'prompt', 'command', and 'output' keys,
        or {'error': 'no_command_found'} if no command was detected
    """
    permissions.assert_allowed(session_name, "get_last_command_output")
    result = tmux_lib.get_last_command(session_name)
    if result is None:
        return {"error": "no_command_found"}
    return {"prompt": result.prompt, "command": result.command, "output": result.output}


def create_single_session_server(
    session: str, socket: str | None = None, pane: str | None = None
) -> FastMCP:
    """Create a server whose tools are bound to one session and optional pane."""
    if not isinstance(session, str) or not session.strip():
        raise ValueError("A non-empty session is required")
    if socket is not None and (not isinstance(socket, str) or not socket.strip()):
        raise ValueError("Socket must be a non-empty string")
    if pane is not None and (not isinstance(pane, str) or not re.fullmatch(r"%\d+", pane)):
        raise ValueError("Pane must be a tmux pane ID, for example %0")

    server = FastMCP("tmux")
    for fn in (get_last_lines, send_command, send_interrupt, execute_command,
               wait_for_completion, get_last_command_output):
        def bind_tool(tool):
            @wraps(tool)
            async def bound_tool(*args, **kwargs):
                token = tmux_lib._bound_target.set((session, socket, pane))
                try:
                    return await asyncio.to_thread(tool, session, *args, **kwargs)
                finally:
                    tmux_lib._bound_target.reset(token)

            signature = inspect.signature(tool)
            bound_tool.__signature__ = signature.replace(
                parameters=[p for p in signature.parameters.values()
                            if p.name != "session_name"]
            )
            bound_tool.__doc__ = re.sub(
                r"^\s*session_name:.*\n", "", tool.__doc__, flags=re.MULTILINE
            )
            server.tool()(bound_tool)

        bind_tool(fn)
    return server


def main():
    parser = argparse.ArgumentParser(description="Serve tmux MCP tools")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--session", help="bind tools to this tmux session")
    mode.add_argument("--multi-session", action="store_true",
                      help="ignore singleSession configuration")
    parser.add_argument("--socket", help="tmux socket for the bound session")
    parser.add_argument("--pane", help="tmux pane ID within the bound session")
    args = parser.parse_args()
    try:
        if args.multi_session and (args.socket is not None or args.pane is not None):
            raise ValueError("--multi-session cannot be combined with --socket or --pane")
        if args.session is not None:
            # A command-line target replaces, rather than mixes with, a config target.
            settings = {"session": args.session}
        elif args.multi_session:
            settings = {}
        else:
            settings = config.single_session_settings()
        if args.socket is not None:
            settings["socket"] = args.socket
        if args.pane is not None:
            settings["pane"] = args.pane
        if settings and not settings.get("session"):
            raise ValueError("--socket and --pane require a bound session")
        server = create_single_session_server(**settings) if settings else mcp
    except ValueError as exc:
        parser.error(str(exc))
    server.run()


if __name__ == "__main__":
    main()

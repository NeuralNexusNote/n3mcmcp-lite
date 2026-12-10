"""MCP thin client (spec §4.6): stdio, answers initialize and tools/list itself, forwards tools/call.

It loads no model and (apart from the direct save) opens no Redis connection.
Nothing but MCP messages goes to stdout.
"""
import os as _os
import sys as _sys

if __name__ == "__main__":
    # Safe import path. Started as `python -m <package>.<module>`, Python has put the current folder
    # first on sys.path, so a file there named like a module imported below would run inside this
    # program. Drop that entry, unless this package itself lives in the current folder (a source
    # checkout run in place). Nothing else may be imported before this block.
    try:
        _cwd = _os.path.normcase(_os.path.abspath(_os.getcwd()))
        _pkg_parent = _os.path.normcase(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
        if _sys.path and _os.path.normcase(_os.path.abspath(_sys.path[0])) == _cwd and _pkg_parent != _cwd:
            del _sys.path[0]
    except Exception:  # noqa: BLE001
        pass

import sys

for _stream_name in ("stdin", "stdout", "stderr"):
    _stream = getattr(sys, _stream_name, None)
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8")
        except Exception:
            pass

import asyncio
import importlib
import os
import threading
import uuid

from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent

from n3mc_mcp import __version__, cli, config, tools
from n3mc_mcp.instructions import INSTRUCTIONS
from n3mc_mcp.tooldefs import TOOL_NAMES, TOOLS

SERVER_NAME = "n3mc-workingmemory"
PROCESS_SESSION = str(uuid.uuid4())
# Compiled modules that a direct save or a server start loads later. Importing
# them while stdio is reading stdin can freeze the process on Windows.
_PRELOAD = ("psutil", "hiredis", "uuid_utils", "ssl", "select", "socket", "subprocess", "urllib.request",
            "http.client", "hashlib", "array", "math", "unicodedata", "ctypes")

_config = None


def reload_config() -> dict:
    """Read config.json again; keep the last readable one when it cannot be read."""
    global _config
    fresh = config.load_config()
    if _config is None or not fresh.get("_unreadable"):
        _config = fresh
    return _config


def fill_arguments(name: str, args: dict, client_name: str = None) -> dict:
    args = dict(args)

    def blank(key):
        value = args.get(key)
        return value is None or (isinstance(value, str) and not value.strip())

    if name in ("search_memory", "save_memory") and blank("session_id"):
        args["session_id"] = os.environ.get("N3MC_SESSION_ID") or PROCESS_SESSION
    if name == "save_memory" and blank("agent_name"):
        for value in (os.environ.get("N3MC_AGENT_NAME"), client_name):
            if value and value.strip():
                args["agent_name"] = value.strip()
                break
        else:
            args.pop("agent_name", None)
    return args


async def list_tools():
    return TOOLS


async def call_tool(name: str, arguments, client_name: str = None) -> list:
    try:
        args = arguments if isinstance(arguments, dict) else {}
        if name not in TOOL_NAMES:
            text = tools.unknown_tool_text(name) + tools._NUDGE_GENERIC
        else:
            args = fill_arguments(name, args, client_name)
            cfg = reload_config()
            text = await asyncio.to_thread(cli.forward_tool, cfg, name, args, True)
    except Exception as exc:  # noqa: BLE001
        print(f"[n3mc-lite] {name} failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        text = f"Error: {exc}" + tools._NUDGE_GENERIC
    return [TextContent(type="text", text=text)]


def build_server() -> Server:
    server = Server(SERVER_NAME, version=__version__, instructions=INSTRUCTIONS)
    server.list_tools()(list_tools)

    async def handler(name: str, arguments: dict):
        try:
            client_name = server.request_context.session.client_params.clientInfo.name
        except (LookupError, AttributeError):
            client_name = None
        return await call_tool(name, arguments, client_name)

    try:
        register = server.call_tool(validate_input=False)
    except TypeError:
        register = server.call_tool()
    register(handler)
    return server


def _start_in_background() -> None:
    def start():
        try:
            cli.ensure_server(reload_config())
        except Exception as exc:  # noqa: BLE001
            print(f"[n3mc-lite] could not start the memory server: {exc}", file=sys.stderr)

    threading.Thread(target=start, name="n3mc-ensure-server", daemon=True).start()


async def _serve(server: Server) -> None:
    async with stdio_server() as (read_stream, write_stream):
        _start_in_background()
        await server.run(read_stream, write_stream, server.create_initialization_options())


def run() -> None:
    for module in _PRELOAD:
        try:
            importlib.import_module(module)
        except ImportError:
            pass
    reload_config()
    try:
        asyncio.run(_serve(build_server()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    run()

"""UserPromptSubmit hook entry: audit.log, then `cli --hook-submit` (spec §12.1, §12.2).

Both entries always exit 0: the text is already safe in audit.log.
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

import json
import os
import subprocess
import time

from n3mc_mcp import paths

CHILD_TIMEOUT = 55  # shared by all the steps of one entry; the hook itself has 60 s


def read_stdin() -> bytes:
    try:
        buffer = getattr(sys.stdin, "buffer", None)
        if buffer is not None:
            return buffer.read()
        return sys.stdin.read().encode("utf-8", "surrogateescape")
    except Exception as exc:  # noqa: BLE001
        print(f"[n3mc-lite] could not read the hook input: {exc}", file=sys.stderr)
        return b""


def run_hook(event: str, steps: tuple) -> None:
    try:
        raw = read_stdin()
        text = raw.decode("utf-8", "replace")
        try:
            payload = json.loads(text.lstrip("﻿"))
        except ValueError:
            payload = {"raw": text}
        stamp = paths.utc_now_iso()
        paths.audit_append({"ts": stamp, "hook": event, "raw": text[:4096], "payload": payload})

        environment = dict(os.environ, N3MC_AUDIT_TS=stamp)
        extra = ["--uvx"] if "--uvx" in sys.argv[1:] else []
        deadline = time.monotonic() + CHILD_TIMEOUT
        sys.stdout.flush()
        for step in steps:
            try:
                # stdout is inherited: what the child printed stays even after a timeout.
                subprocess.run([*paths.python_cmd(), "-m", "n3mc_mcp.cli", step, *extra], input=raw,
                               env=environment, timeout=max(1.0, deadline - time.monotonic()))
            except Exception as exc:  # noqa: BLE001
                print(f"[n3mc-lite] {step} failed: {type(exc).__name__}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"[n3mc-lite] hook failed: {type(exc).__name__}: {exc}", file=sys.stderr)


def main() -> None:
    run_hook("UserPromptSubmit", ("--hook-submit",))


if __name__ == "__main__":
    main()
    sys.exit(0)

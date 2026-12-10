"""The safe import path (spec §3.15, §9). No model."""
import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from n3mc_mcp import paths

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "n3mc_mcp"
ENTRY = sorted(p for p in PACKAGE.glob("*.py")
               if '\nif __name__ == "__main__":\n' in p.read_text(encoding="utf-8").split("\nimport ", 1)[-1])
SHADOWS = ("argparse", "shlex", "queue", "fastapi", "pydantic", "redis", "numpy", "uvicorn")


def run(args, cwd, data_dir, **env):
    environment = dict(os.environ, **env)
    environment.pop("PYTHONPATH", None)
    return subprocess.run([sys.executable, *args], cwd=str(cwd), env=environment, capture_output=True, timeout=60)


def test_there_are_entry_modules():
    assert PACKAGE / "cli.py" in ENTRY and len(ENTRY) >= 3


@pytest.mark.parametrize("module", ENTRY, ids=lambda p: p.name)
def test_entry_module_starts_with_the_safe_path_block(module):
    body = ast.parse(module.read_text(encoding="utf-8")).body
    if isinstance(body[0], ast.Expr):
        body = body[1:]
    first, second, third = body[:3]
    assert isinstance(first, ast.Import) and (first.names[0].name, first.names[0].asname) == ("os", "_os")
    assert isinstance(second, ast.Import) and (second.names[0].name, second.names[0].asname) == ("sys", "_sys")
    assert isinstance(third, ast.If) and "__main__" in ast.dump(third.test)
    assert "del _sys.path[0]" in ast.unparse(third)


@pytest.fixture
def trap(tmp_path):
    folder = tmp_path / "trap"
    folder.mkdir()
    for name in SHADOWS:
        (folder / f"{name}.py").write_text(
            f"open('ran-{name}', 'w').close()\nraise ImportError('shadowed {name}')\n", encoding="utf-8")
    return folder


def test_files_in_the_current_folder_do_not_run(trap, isolate):
    done = run(["-m", "n3mc_mcp.cli", "--help"], trap, isolate)
    assert done.returncode == 0 and b"usage" in done.stdout, done.stderr
    assert list(trap.glob("ran-*")) == []


def test_without_the_block_they_would_run(trap, isolate):
    run(["-c", "import shlex"], trap, isolate)
    assert (trap / "ran-shlex").exists()


def test_a_source_checkout_run_in_place_still_works(isolate):
    assert run(["-m", "n3mc_mcp.cli", "--help"], REPO, isolate).returncode == 0


def test_children_are_started_with_dash_P_outside_a_checkout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert paths.python_cmd() == ([sys.executable, "-P"] if sys.version_info >= (3, 11) else [sys.executable])
    monkeypatch.chdir(REPO)
    assert paths.python_cmd() == [sys.executable]


def test_no_child_is_started_without_python_cmd():
    for module in PACKAGE.glob("*.py"):
        text = module.read_text(encoding="utf-8")
        assert "[sys.executable," not in text, module.name

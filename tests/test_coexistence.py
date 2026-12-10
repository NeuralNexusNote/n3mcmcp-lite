"""Layer 10: --init, plugin files, coexistence with Free / Pro (spec §9). A temporary HOME only."""
import json
import os
import shlex
import sys
from pathlib import Path

import pytest

from n3mc_mcp import __version__, cli, config, paths

from conftest import REPO


def settings_path():
    return Path(os.path.expanduser("~")) / ".claude" / "settings.json"


def settings():
    return json.loads(settings_path().read_text(encoding="utf-8"))


def write_settings(value):
    settings_path().parent.mkdir(parents=True, exist_ok=True)
    settings_path().write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")


def commands(event):
    return [h.get("command") for g in settings()["hooks"][event] for h in g.get("hooks", [])]


def backups():
    return list(settings_path().parent.glob("settings.json.bak-n3mc-lite-*"))


class TestInit:
    def test_registers_and_is_idempotent(self, capsys):
        assert cli.main(["--init"]) == 0
        assert "N3MC Lite hooks registered in" in capsys.readouterr().out and not backups()
        for event, name in (("UserPromptSubmit", "n3mc-lite-hook"), ("Stop", "n3mc-lite-stop-hook")):
            (entry,) = settings()["hooks"][event]
            hook = entry["hooks"][0]
            assert hook["timeout"] == 60 and cli.is_own_hook(hook["command"], event)
            assert "\\" not in hook["command"].replace('\\"', "")
        assert set(cli.permission_rules()) <= set(settings()["permissions"]["allow"])
        assert not any("--delete" in r or "--init" in r for r in settings()["permissions"]["allow"])
        written = settings_path().stat().st_mtime_ns
        cli.main(["--init"])
        assert settings_path().stat().st_mtime_ns == written and not backups()

    def test_shell_path(self, monkeypatch):
        assert cli.shell_path("/usr/bin/python") == "/usr/bin/python"
        assert cli.shell_path("C:/PROGRA~1/x.exe") == "C:/PROGRA~1/x.exe"
        monkeypatch.setattr(cli, "_short_path", lambda p: "")
        for value in ("/a b/x", "/O'Brien/x", "/a&b/x"):
            assert cli.shell_path(value) == f'"{value}"'
        assert cli.shell_path("/a$`/x") == '"/a\\$\\`/x"'

    def test_quoted_hook_is_recognized(self, tmp_path, monkeypatch, capsys):
        folder = tmp_path / "O'Brien"
        folder.mkdir()
        for name in ("n3mc-lite-hook", "n3mc-lite-stop-hook"):
            (folder / (name + ".exe")).write_bytes(b"")
        monkeypatch.setattr(cli.sysconfig, "get_path", lambda *a: str(folder))
        monkeypatch.setattr(cli, "_short_path", lambda p: "")
        cli.main(["--init"])
        assert commands("Stop")[0].startswith('"')
        path = (folder / "n3mc-lite-stop-hook.exe").as_posix()
        assert f"The hook command for Stop starts with a quote because {path} contains a space" in capsys.readouterr().out
        cli.main(["--init"])
        assert len(commands("Stop")) == 1

    def test_backup_and_invalid_file(self, capsys):
        write_settings({"theme": "dark"})
        cli.main(["--init"])
        assert len(backups()) == 1 and settings()["theme"] == "dark"
        for bad in ("{nope", json.dumps({"hooks": []}), json.dumps({"permissions": {"allow": "x"}})):
            write_settings(bad)
            assert cli.main(["--init"]) == 1 and settings_path().read_text(encoding="utf-8") == bad

    @pytest.mark.parametrize("old", [
        "C:\\old\\Scripts\\n3mc-lite-hook.exe", "python -m n3mc_mcp.lite_hook",
        '"C:/p y/python.exe" -m n3mc_mcp.lite_hook',
        "python " + str(Path(cli.__file__).parent / "lite_hook.py").replace("/", "\\")])
    def test_own_forms_are_replaced(self, old):
        write_settings({"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": old}]}]}})
        cli.main(["--init"])
        assert len(commands("UserPromptSubmit")) == 1 and commands("UserPromptSubmit")[0] != old


class TestInitNonStringCommand:
    def test_kept(self):
        write_settings({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": None},
                                                      {"type": "command", "command": 7}]}]}})
        assert cli.main(["--init"]) == 0
        assert commands("Stop")[:2] == [None, 7] and len(commands("Stop")) == 3


class TestKeepsOtherProducts:
    OTHERS = {"UserPromptSubmit": ["n3mc-hook", 'python "C:/pro/n3memorycore_pro/n3mc_hook.py"', "n3mc-pro-hook",
                                   "echo hi"],
              "Stop": ["n3mc-stop-hook.exe", "python -m n3memorycore.n3mc_stop_hook"]}

    def test_kept_and_reported(self, capsys):
        write_settings({"hooks": {e: [{"hooks": [{"type": "command", "command": c}]} for c in cs]
                                  for e, cs in self.OTHERS.items()}})
        cli.main(["--init"])
        out = capsys.readouterr().out
        for event, others in self.OTHERS.items():
            assert commands(event)[:-1] == others
            for command in others:
                assert (f"Another N3MC hook is registered for {event} and was left in place: {command}" in out) == (
                    "n3mc" in command)

    def test_free_rule_does_not_match_lite(self, capsys):
        cli.main(["--init"])
        for event, names, module in (("UserPromptSubmit", "n3mc-hook", "n3memorycore.n3mc_hook"),
                                     ("Stop", "n3mc-stop-hook", "n3memorycore.n3mc_stop_hook")):
            tokens = shlex.split(commands(event)[0])
            first = os.path.basename(tokens[0]).lower().removesuffix(".exe")
            assert first != names and module not in tokens
            assert not any(os.path.basename(t) in ("n3mc_hook.py", "n3mc_stop_hook.py") for t in tokens)


class TestPluginEnabled:
    def test_message(self, capsys):
        write_settings({"enabledPlugins": {"n3mc-workingmemory@neuralnexusnote": True}})
        cli.main(["--init"])
        out = capsys.readouterr().out
        assert f"The n3mc-workingmemory plugin is enabled" in out and f"=={__version__}" in out
        assert commands("Stop")
        assert out.index("plugin is enabled") < out.index("N3MC Lite hooks registered")

    def test_message_comes_before_the_hook_notices(self, capsys):
        write_settings({"enabledPlugins": {"n3mc-workingmemory@neuralnexusnote": True},
                        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "n3mc-stop-hook"}]}]}})
        cli.main(["--init"])
        out = capsys.readouterr().out
        assert out.index("plugin is enabled") < out.index("Another N3MC hook")


class TestPluginRegistersMcp:
    def test_files(self):
        base = REPO / "plugins" / "n3mc-workingmemory"
        plugin = json.loads((base / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        assert plugin["mcpServers"]["n3mc-workingmemory"] == {
            "command": "uvx", "args": ["--from", f"n3memorycore-mcp-lite=={__version__}", "n3mc-workingmemory"]}
        assert plugin["version"] == __version__
        assert list(json.loads((base / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]) == [
            "SessionStart"]
        marketplace = json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        assert len(marketplace["plugins"]) == 1

    def test_init_does_not_touch_mcp_files(self, tmp_path, monkeypatch, capsys):
        home = Path(os.path.expanduser("~"))
        entry = {"mcpServers": {"n3mc-workingmemory": {"command": "x"}}}
        claude = json.dumps(dict(entry, projects={"P": entry}))
        (home / ".claude.json").write_text(claude, encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".mcp.json").write_text(json.dumps(entry), encoding="utf-8")
        cli.main(["--init"])
        out = capsys.readouterr().out
        assert out.count("An MCP registration of n3mc-workingmemory was found") == 3 and ", project P)" in out
        assert (home / ".claude.json").read_text(encoding="utf-8") == claude
        assert json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8")) == entry
        assert "mcpServers" not in settings()


class TestSeparateNames:
    def test_names(self, monkeypatch):
        assert config.DEFAULTS["server_port"] == 18524 not in (18520, 18521)
        assert paths.default_data_dir().endswith(".n3mc-workingmemory")
        assert paths.pid_path().endswith("n3mc-lite.pid")
        assert all(name.startswith("n3mc-lite") for name, _ in cli.OURS.values())


class TestRulesFile:
    def path(self, tmp_path):
        return tmp_path / ".claude" / "rules" / "n3mc-lite-behavior.md"

    def test_forms_and_hand_edits(self, tmp_path):
        cli._ensure_rules_md(str(tmp_path), False)
        pip_text = self.path(tmp_path).read_text(encoding="utf-8")
        assert pip_text.splitlines()[0] == "<!-- n3mc-lite-behavior v1 -->"
        assert f"{cli.shell_path(sys.executable)} -m n3mc_mcp.cli --search" in pip_text and "{cli}" not in pip_text
        cli._ensure_rules_md(str(tmp_path), True)
        assert f"uvx --from n3memorycore-mcp-lite=={__version__} n3mc-lite --search" in self.path(
            tmp_path).read_text(encoding="utf-8")
        assert len(list(self.path(tmp_path).parent.glob("*.bak-n3mc-lite-*"))) == 1
        self.path(tmp_path).write_text("my own rules\n", encoding="utf-8")
        cli._ensure_rules_md(str(tmp_path), False)
        assert self.path(tmp_path).read_text(encoding="utf-8") == "my own rules\n"
        assert any(k.startswith("rules_md_edited:") for k in cli._read_notices())
        self.path(tmp_path).unlink()
        cli._ensure_rules_md(str(tmp_path), False)
        cli._ensure_rules_md(str(tmp_path), False)
        assert not any(k.startswith("rules_md_edited:") for k in cli._read_notices())

    def test_matches_the_english_spec(self):
        spec = (REPO / "N3MemoryCore_v2.3.0_MCP_Spec_EN.md").read_text(encoding="utf-8").replace("\r\n", "\n")
        assert "````markdown\n" + cli._RULES_MD_TEMPLATE + "````" in spec

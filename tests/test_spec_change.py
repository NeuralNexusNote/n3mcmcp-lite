"""The rules template v2 (only the last message of a Claude turn is saved) and the private audit.log (spec 7, 12.9)."""
import hashlib
import os
import stat

import pytest

from n3mc_mcp import cli, paths


class TestRulesTemplateV2:
    def test_text(self):
        t = cli._RULES_MD_TEMPLATE
        assert t.splitlines()[0] == "<!-- n3mc-lite-behavior v2 -->"
        assert "Of each Claude turn only the last message is saved" in t
        assert cli._KNOWN_RULES_MD_HASHES == {"06240b36824257a4"}
        assert hashlib.sha256(t.encode("utf-8")).hexdigest()[:16] not in cli._KNOWN_RULES_MD_HASHES

    def test_v1_file_is_replaced(self, tmp_path, monkeypatch):
        rules = tmp_path / ".claude" / "rules"
        rules.mkdir(parents=True)
        f = rules / "n3mc-lite-behavior.md"
        v1 = "stand-in for the v1 template\n"
        monkeypatch.setattr(cli, "_KNOWN_RULES_MD_HASHES", {hashlib.sha256(v1.encode()).hexdigest()[:16]})
        f.write_text(v1, encoding="utf-8")
        cli._ensure_rules_md(str(tmp_path), False)
        assert f.read_text(encoding="utf-8").startswith("<!-- n3mc-lite-behavior v2 -->")
        assert [x for x in os.listdir(rules) if x.startswith("n3mc-lite-behavior.md.bak-n3mc-lite-")]


class TestAuditLogIsPrivate:
    def test_write_works(self):
        paths.audit_append({"x": 1})
        assert open(paths.audit_log_path(), encoding="utf-8").read().strip() == '{"x": 1}'

    @pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
    def test_new_files_private(self):
        old = os.umask(0o002)
        try:
            paths.audit_append({"x": 1})
        finally:
            os.umask(old)
        assert stat.S_IMODE(os.stat(paths.audit_log_path()).st_mode) == 0o600
        assert stat.S_IMODE(os.stat(paths.data_dir()).st_mode) == 0o700

    @pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
    def test_earlier_modes_tightened(self):
        folder = paths.ensure_data_dir()
        log = paths.audit_log_path()
        for f in (log, log + ".1"):
            with open(f, "w") as h:
                h.write("x\n")
            os.chmod(f, 0o664)
        os.chmod(folder, 0o775)
        paths.audit_append({"x": 1})
        assert stat.S_IMODE(os.stat(log).st_mode) == 0o600
        assert stat.S_IMODE(os.stat(log + ".1").st_mode) == 0o600
        assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700

    def test_failing_chmod_does_not_fail_write(self, monkeypatch):
        def boom(*a, **k):
            raise OSError("no")
        monkeypatch.setattr(os, "chmod", boom)
        paths.audit_append({"y": 2})
        assert '{"y": 2}' in open(paths.audit_log_path(), encoding="utf-8").read()

"""Failure evidence and source-freeze guards without rebuilding distributions."""
import json
from pathlib import Path
import subprocess

import pytest

from tools.verification import final_verify as verification


def _repository(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    (root / "record.txt").write_text("frozen")
    subprocess.run(["git", "-C", str(root), "add", "record.txt"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Verification test",
                    "-c", "user.email=verification@example.invalid", "commit", "--quiet", "-m", "fixture"], check=True)
    return root, subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()


def test_dirty_source_refuses_build_before_output_creation(tmp_path, monkeypatch):
    root, commit = _repository(tmp_path)
    (root / "record.txt").write_text("changed after freeze")
    monkeypatch.setattr(verification.Commands, "run", lambda *a, **k: pytest.fail("Build reached dirty source"))
    output = tmp_path / "results"
    with pytest.raises(RuntimeError, match="frozen, clean"):
        verification.main(["--source", str(root), "--expected-commit", commit,
                           "--mode", "packaging", "--output", str(output)])
    assert not output.exists()


def test_build_failure_preserves_exit_code_and_never_claims_success(tmp_path, monkeypatch):
    root, commit = _repository(tmp_path)
    monkeypatch.setattr(verification, "assert_frozen", lambda *a: None)
    def fail(arguments, **kwargs):
        assert arguments[0] == "selected-python"
        assert arguments[1:3] == ["-m", "build"]
        assert "PYTHONPATH" not in kwargs["env"]
        assert "PIP_TARGET" not in kwargs["env"]
        kwargs["stdout"].write("deliberate build failure")
        return subprocess.CompletedProcess(arguments, 17)
    monkeypatch.setattr(verification.subprocess, "run", fail)
    monkeypatch.setenv("PYTHONPATH", "/untrusted/source")
    monkeypatch.setenv("PIP_TARGET", "/untrusted/target")
    output = tmp_path / "results"
    status = verification.main(["--source", str(root), "--expected-commit", commit,
                                "--python", "selected-python", "--mode", "packaging", "--output", str(output)])
    assert status == 1
    report = json.loads((output / "report.json").read_text())
    assert report["passed"] is False
    assert report["commands"][0]["exit_code"] == 17
    assert report["commands"][0]["name"] == "build"
    assert (output / "build.log").read_text() == "deliberate build failure"


def test_smoke_requires_one_complete_result_record():
    with pytest.raises(ValueError, match="one complete"):
        verification.smoke_result("VERIFICATION_JSON={}\nVERIFICATION_JSON={}")
    with pytest.raises(ValueError, match="one complete"):
        verification.smoke_result("Process exited without performing functional checks")
    assert verification.smoke_result('diagnostic\nVERIFICATION_JSON={"version":"test"}') == {"version": "test"}


def test_docker_runtime_mount_is_readable_without_exposing_logs(tmp_path, monkeypatch):
    import os
    import stat
    smoke = tmp_path / "private-checkout-helper.py"
    smoke.write_text("# public helper")
    smoke.chmod(0o600)
    original_mode = stat.S_IMODE(smoke.stat().st_mode)
    output = tmp_path / "results"
    output.mkdir()
    calls = []
    class FakeCommands:
        def __init__(self):
            self.output = output
        def run(self, name, arguments, **kwargs):
            calls.append(arguments)
            return 'VERIFICATION_JSON={"synthetic":true}'
    monkeypatch.setattr(verification.subprocess, "check_output", lambda *a, **k: "sha256:test\n")
    result = verification.verify_docker(tmp_path, "a" * 40, None, FakeCommands(), smoke)
    staged = output / "runtime_smoke.container.py"
    assert staged.read_bytes() == smoke.read_bytes()
    staged_mode = stat.S_IMODE(staged.stat().st_mode)
    if os.name == "nt":
        # Windows chmod exposes the read-only attribute, not POSIX ACL bits.
        assert staged_mode & stat.S_IREAD
        assert not (staged_mode & stat.S_IWRITE)
    else:
        assert staged_mode == 0o444
        assert original_mode == 0o600
    assert stat.S_IMODE(smoke.stat().st_mode) == original_mode
    assert calls[1][calls[1].index("--network") + 1] == "none"
    assert str(staged) + ":/tmp/runtime_smoke.py:ro" in calls[1]
    assert calls[1].count("-v") == 1
    assert result["checks"]["synthetic"] is True

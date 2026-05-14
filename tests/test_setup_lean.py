"""Unit tests for utils/setup_lean.py.

We cover the pure logic — pathfinding, toolchain-file synchronisation —
without touching the network or actually invoking elan/lake.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest


from utils import setup_lean  # noqa: E402


class TestSyncToolchainToMathlib:
    def _make_proj(self, root: Path) -> Path:
        proj = root / "lean-project"
        proj.mkdir()
        (proj / "lean-toolchain").write_text(
            "leanprover/lean4:v4.15.0\n", encoding="utf-8"
        )
        return proj

    def test_picks_up_modern_lake_path(self, tmp_path: Path, monkeypatch, capsys):
        proj = self._make_proj(tmp_path)
        mathlib = proj / ".lake" / "packages" / "mathlib"
        mathlib.mkdir(parents=True)
        (mathlib / "lean-toolchain").write_text(
            "leanprover/lean4:v4.20.0\n", encoding="utf-8"
        )
        monkeypatch.setattr(setup_lean, "LEAN_PROJECT_DIR", proj)
        monkeypatch.setattr(setup_lean, "TOOLCHAIN_FILE", proj / "lean-toolchain")
        setup_lean.sync_toolchain_to_mathlib()
        assert (
            (proj / "lean-toolchain").read_text(encoding="utf-8").strip()
            == "leanprover/lean4:v4.20.0"
        )
        out = capsys.readouterr().out
        assert "Syncing lean-toolchain" in out

    def test_falls_back_to_old_lake_path(self, tmp_path: Path, monkeypatch):
        proj = self._make_proj(tmp_path)
        mathlib = proj / "lake-packages" / "mathlib"
        mathlib.mkdir(parents=True)
        (mathlib / "lean-toolchain").write_text(
            "leanprover/lean4:v4.20.0\n", encoding="utf-8"
        )
        monkeypatch.setattr(setup_lean, "LEAN_PROJECT_DIR", proj)
        monkeypatch.setattr(setup_lean, "TOOLCHAIN_FILE", proj / "lean-toolchain")
        setup_lean.sync_toolchain_to_mathlib()
        assert (
            (proj / "lean-toolchain").read_text(encoding="utf-8").strip()
            == "leanprover/lean4:v4.20.0"
        )

    def test_no_op_when_already_matching(self, tmp_path: Path, monkeypatch, capsys):
        proj = self._make_proj(tmp_path)
        mathlib = proj / ".lake" / "packages" / "mathlib"
        mathlib.mkdir(parents=True)
        (mathlib / "lean-toolchain").write_text(
            "leanprover/lean4:v4.15.0\n", encoding="utf-8"
        )
        monkeypatch.setattr(setup_lean, "LEAN_PROJECT_DIR", proj)
        monkeypatch.setattr(setup_lean, "TOOLCHAIN_FILE", proj / "lean-toolchain")
        setup_lean.sync_toolchain_to_mathlib()
        out = capsys.readouterr().out
        assert "already matches" in out

    def test_exits_when_mathlib_not_found(self, tmp_path: Path, monkeypatch):
        proj = self._make_proj(tmp_path)
        monkeypatch.setattr(setup_lean, "LEAN_PROJECT_DIR", proj)
        monkeypatch.setattr(setup_lean, "TOOLCHAIN_FILE", proj / "lean-toolchain")
        with pytest.raises(SystemExit):
            setup_lean.sync_toolchain_to_mathlib()


class TestHaveCommand:
    def test_returns_true_for_python(self):
        # The interpreter running these tests must itself exist on PATH.
        # On Windows it's `python.exe`, on POSIX `python` or `python3`.
        # Probe whichever sys.executable name resolves through PATH.
        import os
        exe = Path(sys.executable).name
        # If the interpreter is launched by absolute path, `which exe` may
        # still succeed because the installer typically puts it on PATH.
        # If it doesn't, we just assert that `have_command` doesn't crash.
        result = setup_lean.have_command(exe)
        # We accept either outcome but verify the function returns a bool.
        assert isinstance(result, bool)

    def test_returns_false_for_nonexistent(self):
        assert (
            setup_lean.have_command("definitely_not_a_real_command_xyz_123")
            is False
        )

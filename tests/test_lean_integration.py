"""Lean integration tests.

These run the real `lake build` against actual Lean source. They are
gated on `lake` being on PATH so they're skipped in environments where
the toolchain isn't installed (the rest of the test suite still runs).

Coverage:
  - `Spec` and `Spec.Common` already build (the setup_lean.py run left
    them in a clean state) — `test_spec_common_builds` re-confirms.
  - A throwaway property file written into Spec/Properties/Test/ builds
    against Mathlib, exercising the translation conventions baked into
    Common.lean.
  - `formalize.regenerate_spec_root()` plus a fresh `lake build` works
    end-to-end on a real property file.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest


import formalize  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
LEAN_PROJECT_DIR = REPO_ROOT / "lean-project"
PROPERTIES_DIR = LEAN_PROJECT_DIR / "Spec" / "Properties"

pytestmark = pytest.mark.skipif(
    shutil.which("lake") is None,
    reason="lake not on PATH; run utils/setup_lean.py first",
)


def _lake_build(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["lake", "build", *args],
        cwd=str(LEAN_PROJECT_DIR),
        capture_output=True,
        text=True,
        timeout=600,
    )


def test_spec_common_builds():
    """Spec.Common (the convention module) must build cleanly."""
    result = _lake_build("Spec.Common")
    assert result.returncode == 0, (
        f"lake build Spec.Common failed.\nstdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )


def test_spec_root_builds():
    """The root Spec module must build (re-exports Common)."""
    result = _lake_build("Spec")
    assert result.returncode == 0, (
        f"lake build Spec failed.\nstdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )


def test_throwaway_property_builds_against_mathlib():
    """Write a hand-crafted property file using the conventions from
    Common.lean and verify it type-checks. This is the closest possible
    proxy for what the /formalize agent produces.

    The property: for every non-negative real x, x + 0 = x.
    Uses Spec.NonNegReal from Common.lean (so the test fails if our
    refinement-alias plumbing is broken).
    """
    test_dir = PROPERTIES_DIR / "TestSmoke" / "_throwaway"
    test_dir.mkdir(parents=True, exist_ok=True)
    lean_file = test_dir / "addZero.lean"
    lean_file.write_text(
        """\
/-
Smoke test property: x + 0 = x for any non-negative real x.

Translation notes:
- Strategy `st.floats(min_value=0, allow_nan=False, allow_infinity=False)`
  maps to `Spec.NonNegReal`.
- The Python function is modelled as a pure identity-like axiom; this
  test only checks that the conventions parse and type-check.
-/

import Spec.Common

namespace Spec.Properties.TestSmoke.Throwaway

open Spec

theorem addZero_smoke : ∀ x : NonNegReal, x.val + 0 = x.val := by
  intro x
  exact add_zero x.val

end Spec.Properties.TestSmoke.Throwaway
""",
        encoding="utf-8",
    )

    try:
        result = _lake_build("Spec.Properties.TestSmoke._throwaway.addZero")
        assert result.returncode == 0, (
            f"lake build of throwaway property failed.\nstdout:\n{result.stdout}\n"
            f"stderr:\n{result.stderr}"
        )
    finally:
        # Always remove the throwaway file/dir so it doesn't pollute the
        # repo or get auto-imported by a future regenerate_spec_root().
        shutil.rmtree(test_dir, ignore_errors=True)
        # Walk up and clean empty parent dirs (TestSmoke/) too.
        parent = test_dir.parent
        if parent.exists() and not any(parent.iterdir()):
            parent.rmdir()


def test_regenerate_spec_root_then_lake_build():
    """Write a property file, regenerate Spec.lean's import block via
    formalize.regenerate_spec_root(), and confirm `lake build` still
    passes — i.e. our import generation produces a valid module path.
    """
    test_dir = PROPERTIES_DIR / "TestRegen" / "_throwaway"
    test_dir.mkdir(parents=True, exist_ok=True)
    lean_file = test_dir / "trivial.lean"
    lean_file.write_text(
        """\
import Spec.Common

namespace Spec.Properties.TestRegen.Throwaway

theorem trivial_smoke : True := trivial

end Spec.Properties.TestRegen.Throwaway
""",
        encoding="utf-8",
    )

    spec_root = LEAN_PROJECT_DIR / "Spec.lean"
    original = spec_root.read_text(encoding="utf-8")
    try:
        n = formalize.regenerate_spec_root()
        assert n >= 1
        body = spec_root.read_text(encoding="utf-8")
        assert "Spec.Properties.TestRegen._throwaway.trivial" in body, body

        result = _lake_build()
        assert result.returncode == 0, (
            f"lake build (whole project) failed after regen.\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    finally:
        spec_root.write_text(original, encoding="utf-8")
        shutil.rmtree(test_dir, ignore_errors=True)
        parent = test_dir.parent
        if parent.exists() and not any(parent.iterdir()):
            parent.rmdir()

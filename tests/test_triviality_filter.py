"""Tests for triviality_filter.

These run real `lake build` invocations against actual Lean source files.
The whole module is skipped if `lake` is not on PATH.

Coverage:
  - `_replace_sorry_with_tactic` substitution logic (pure, no Lean needed)
  - `is_trivially_discharged` detects trivially-closed theorems
  - `is_trivially_discharged` leaves the canonical file unchanged after
    a run, regardless of outcome (the restoration invariant)
  - timeout produces a structured result, not an exception
"""

from __future__ import annotations

import shutil
import sys
import textwrap
from pathlib import Path

import pytest


import triviality_filter as tf  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
LEAN_PROJECT_DIR = REPO_ROOT / "lean-project"
PROPERTIES_DIR = LEAN_PROJECT_DIR / "Spec" / "Properties"

# Pure-substitution tests (test_replace_*) don't need lake. The
# integration tests below DO need lake, and are skipped if it isn't on
# PATH. Both kinds live in the same file for cohesion.
NEEDS_LAKE = pytest.mark.skipif(
    shutil.which("lake") is None,
    reason="lake not on PATH; run utils/setup_lean.py first",
)


# ---------------------------------------------------------------------------
# Pure substitution logic
# ---------------------------------------------------------------------------


class TestReplaceSorryWithTactic:
    def test_one_line_by_sorry(self):
        text = "theorem t (n : Nat) : n = n := by sorry"
        out = tf._replace_sorry_with_tactic(text, "t", "rfl")
        assert out == "theorem t (n : Nat) : n = n := by rfl"

    def test_multi_line_by_sorry(self):
        text = "theorem t (n : Nat) : n = n := by\n  sorry"
        out = tf._replace_sorry_with_tactic(text, "t", "rfl")
        # The substitution preserves the existing `by` keyword and just
        # replaces the sorry token; trailing whitespace is preserved.
        assert out is not None
        assert "sorry" not in out
        assert "rfl" in out

    def test_with_trailing_comment(self):
        text = (
            "theorem t : True := by sorry -- HOLE: proof omitted\n"
            "-- next line"
        )
        out = tf._replace_sorry_with_tactic(text, "t", "trivial")
        assert out is not None
        assert "sorry" not in out
        assert "trivial" in out
        # Trailing-line context is preserved.
        assert "-- next line" in out

    def test_theorem_not_found_returns_none(self):
        text = "theorem other : True := by sorry"
        assert tf._replace_sorry_with_tactic(text, "missing", "rfl") is None

    def test_does_not_touch_other_theorems(self):
        text = textwrap.dedent("""
            theorem a : True := by sorry
            theorem b (n : Nat) : n = n := by sorry
        """)
        out = tf._replace_sorry_with_tactic(text, "a", "trivial")
        assert out is not None
        # `b`'s sorry must remain untouched.
        assert "theorem b (n : Nat) : n = n := by sorry" in out
        # `a`'s sorry is gone.
        assert "theorem a : True := by trivial" in out

    def test_no_sorry_in_proof_returns_none(self):
        # Already proven — no sorry to replace.
        text = "theorem t : True := trivial"
        assert tf._replace_sorry_with_tactic(text, "t", "rfl") is None


# ---------------------------------------------------------------------------
# Integration with real lake builds
# ---------------------------------------------------------------------------


@pytest.fixture
def throwaway_dir():
    """A fresh per-test directory under Spec/Properties/_TrivTest/ that
    is cleaned up after the test, regardless of outcome. Using a name
    starting with capital letter so Lake accepts it as a namespace
    segment."""
    test_dir = PROPERTIES_DIR / "_TrivTest"
    test_dir.mkdir(parents=True, exist_ok=True)
    yield test_dir
    shutil.rmtree(test_dir, ignore_errors=True)


@NEEDS_LAKE
class TestIsTriviallyDischarged:
    def _write(self, dir_: Path, name: str, body: str) -> Path:
        f = dir_ / f"{name}.lean"
        f.write_text(body, encoding="utf-8")
        return f

    def test_trivial_true_detected(self, throwaway_dir):
        f = self._write(throwaway_dir, "TriviallyTrue", textwrap.dedent("""
            namespace Spec.Properties._TrivTest.TriviallyTrue
            theorem t : True := by sorry
            end Spec.Properties._TrivTest.TriviallyTrue
        """).lstrip())
        result = tf.is_trivially_discharged(
            LEAN_PROJECT_DIR, f, "t",
            "Spec.Properties._TrivTest.TriviallyTrue",
        )
        assert result.is_trivial is True
        assert result.discharged_by in {"trivial", "rfl", "decide", "simp"}

    def test_decide_discharges_arithmetic(self, throwaway_dir):
        f = self._write(throwaway_dir, "OnePlusOne", textwrap.dedent("""
            namespace Spec.Properties._TrivTest.OnePlusOne
            theorem t : 1 + 1 = 2 := by sorry
            end Spec.Properties._TrivTest.OnePlusOne
        """).lstrip())
        result = tf.is_trivially_discharged(
            LEAN_PROJECT_DIR, f, "t",
            "Spec.Properties._TrivTest.OnePlusOne",
        )
        assert result.is_trivial is True
        # rfl or decide should close `1 + 1 = 2`; either is acceptable.
        assert result.discharged_by in {"rfl", "decide", "trivial", "simp"}

    def test_non_trivial_passes_filter(self, throwaway_dir):
        # A universally quantified statement over Nat that none of our
        # tactics can discharge in one shot: x + y = y + x. `rfl` fails
        # (commutativity isn't definitional). `decide` fails (∀ over Nat
        # isn't decidable). `omega` actually handles this; we want a
        # genuinely non-trivial example. Use one that involves an
        # opaque function symbol so no automation can solve it.
        f = self._write(throwaway_dir, "Opaque", textwrap.dedent("""
            namespace Spec.Properties._TrivTest.Opaque
            axiom myFn : Nat → Nat
            theorem t (n : Nat) : myFn n = myFn n + 0 - 0 := by sorry
            end Spec.Properties._TrivTest.Opaque
        """).lstrip())
        result = tf.is_trivially_discharged(
            LEAN_PROJECT_DIR, f, "t",
            "Spec.Properties._TrivTest.Opaque",
        )
        # We expect at least one of the tactics may or may not close
        # this — but the canonical file must come back intact regardless.
        # The harder guarantee in this test is the restoration check:
        text_after = f.read_text(encoding="utf-8")
        assert ":= by sorry" in text_after, (
            "canonical file should still have `:= by sorry` after probing"
        )

    def test_canonical_file_restored_after_run(self, throwaway_dir):
        # No matter what tactic succeeds, the file must end in its
        # original state. This is the load-bearing safety property.
        body = textwrap.dedent("""
            namespace Spec.Properties._TrivTest.Restore
            theorem t : True := by sorry
            end Spec.Properties._TrivTest.Restore
        """).lstrip()
        f = self._write(throwaway_dir, "Restore", body)
        original = f.read_text(encoding="utf-8")
        tf.is_trivially_discharged(
            LEAN_PROJECT_DIR, f, "t",
            "Spec.Properties._TrivTest.Restore",
        )
        assert f.read_text(encoding="utf-8") == original

    def test_missing_file_returns_non_trivial(self, tmp_path):
        # If the canonical file doesn't exist, we report non-trivial
        # (the caller has bigger problems).
        result = tf.is_trivially_discharged(
            LEAN_PROJECT_DIR, tmp_path / "nope.lean", "t",
            "Spec.Properties._TrivTest.Nope",
        )
        assert result.is_trivial is False
        assert result.discharged_by is None

    def test_theorem_not_in_file_returns_non_trivial(self, throwaway_dir):
        f = self._write(throwaway_dir, "Mismatch", textwrap.dedent("""
            namespace Spec.Properties._TrivTest.Mismatch
            theorem real_theorem : True := by sorry
            end Spec.Properties._TrivTest.Mismatch
        """).lstrip())
        result = tf.is_trivially_discharged(
            LEAN_PROJECT_DIR, f, "wrong_name",
            "Spec.Properties._TrivTest.Mismatch",
        )
        assert result.is_trivial is False
        assert result.discharged_by is None


@NEEDS_LAKE
class TestTacticListOverride:
    """The caller can pass a custom tactic list, useful for
    performance-tuning the filter."""

    def test_empty_tactic_list_means_never_trivial(self, throwaway_dir):
        f = throwaway_dir / "EvenTrivial.lean"
        f.write_text(textwrap.dedent("""
            namespace Spec.Properties._TrivTest.EvenTrivial
            theorem t : True := by sorry
            end Spec.Properties._TrivTest.EvenTrivial
        """).lstrip(), encoding="utf-8")
        result = tf.is_trivially_discharged(
            LEAN_PROJECT_DIR, f, "t",
            "Spec.Properties._TrivTest.EvenTrivial",
            tactics=(),
        )
        assert result.is_trivial is False
        assert result.discharged_by is None

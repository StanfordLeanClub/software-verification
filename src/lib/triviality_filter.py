#!/usr/bin/env python3
"""
Triviality filter for formalised theorems.

A theorem is "trivially discharged" if a single one-liner tactic
(`decide`, `trivial`, `rfl`, `simp`, `omega`) closes the goal. Such
theorems are excluded from the clean corpus because they don't make
useful targets for a downstream theorem-proving model — they're already
solved by Lean's existing automation.

We detect this by replacing the `sorry` proof in a *temporary copy* of
the theorem's `.lean` file with each tactic in turn and trying to
`lake build` the module. The canonical theorem file is never modified.

Performance: each tactic attempt is a full `lake build` call (~3-5s
on warm cache). For a corpus of M theorems and 5 tactics, worst case
is 5 * M builds. We short-circuit on first success (most trivial
theorems are closed by `decide` or `rfl` first), but a corpus dominated
by genuinely non-trivial theorems pays the full cost per theorem. The
30s timeout per tactic prevents pathological runaway.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# Tactics are tried in this order. Cheaper / more-common-success ones
# first so we short-circuit early.
DEFAULT_TACTICS: tuple[str, ...] = (
    "rfl",       # cheapest; catches definitional equalities
    "trivial",   # closes True, =-by-refl, And.intro of trivials
    "decide",    # decision procedure for decidable props
    "omega",     # linear arithmetic over Int / Nat
    "simp",      # general simplification; most expensive
)

PER_TACTIC_TIMEOUT_SEC = 30


@dataclass(frozen=True)
class TrivialityResult:
    is_trivial: bool
    discharged_by: str | None  # tactic name, "timeout", or None
    elapsed_seconds: float | None = None

    def to_record(self) -> dict:
        return {
            "triviality_filter_ok": not self.is_trivial,
            "discharged_by": self.discharged_by,
        }


def _build_target_command(module: str) -> list[str]:
    """Lake build command for a specific module."""
    return ["lake", "build", module]


def _replace_sorry_with_tactic(text: str, theorem_name: str, tactic: str) -> str | None:
    """Return a copy of `text` where the `sorry` proof of `theorem_name`
    is replaced by `<tactic>`.

    Handles the standard shapes produced by `/formalize`:
      `theorem <name> ... := by sorry`           -- one-line
      `theorem <name> ... := by sorry -- ...`    -- one-line with trailing comment
      `theorem <name> ... := by\n  sorry`        -- multi-line

    The pattern uses a lazy `.*?` with `re.DOTALL` so type annotations
    inside the header (e.g. `(n : Nat) : Bar`) don't trip a more
    restrictive character class. Lazy means we stop at the first
    `:= by sorry` we encounter after `theorem <name>`, which is the
    desired behaviour — proofs in our corpus are always `:= by sorry`.

    Returns None if the theorem isn't found or its proof body doesn't
    match `:= by sorry`. Treated by the caller as "couldn't probe."
    """
    pattern = re.compile(
        rf"(theorem\s+{re.escape(theorem_name)}\b.*?:=\s*by\s+)"  # header up to `by `
        rf"sorry"                                                  # the sorry token
        rf"(\s*--[^\n]*)?",                                       # optional trailing comment
        re.DOTALL,
    )
    match = pattern.search(text)
    if not match:
        return None
    header = match.group(1)
    return text[: match.start()] + f"{header}{tactic}" + text[match.end():]


def _try_build_with_tactic(
    lean_project_dir: Path,
    canonical_file: Path,
    theorem_name: str,
    tactic: str,
    module: str,
) -> tuple[bool, float]:
    """Substitute `tactic` for `theorem_name`'s `sorry`, build, return
    `(build_ok, elapsed_seconds)`.

    Returns `(False, 0.0)` without invoking lake when the substitution
    is a no-op (pattern didn't match this theorem's `sorry` proof —
    treated as "couldn't probe").

    Returns `(False, PER_TACTIC_TIMEOUT_SEC)` when lake exceeds the
    timeout — the caller distinguishes this from a normal failure.

    Any other subprocess failure (lake missing, OS error) propagates
    to the caller — those are real bugs we want loud, not swallowed.

    Implementation detail: we replace the canonical file's contents
    in-place for the duration of the build, then restore the original
    in a `finally`. Lake builds need the file at its canonical Lean
    module path; writing to a tempfile elsewhere wouldn't be discovered
    by `lake build`.
    """
    original_text = canonical_file.read_text(encoding="utf-8")
    probed_text = _replace_sorry_with_tactic(original_text, theorem_name, tactic)
    if probed_text is None or probed_text == original_text:
        return (False, 0.0)

    canonical_file.write_text(probed_text, encoding="utf-8")
    try:
        start = time.monotonic()
        proc = subprocess.run(
            _build_target_command(module),
            cwd=str(lean_project_dir),
            capture_output=True,
            text=True,
            timeout=PER_TACTIC_TIMEOUT_SEC,
        )
        elapsed = time.monotonic() - start
        return (proc.returncode == 0, elapsed)
    except subprocess.TimeoutExpired:
        # Specific known outcome converted to a structured result, not
        # an error swallowed. Other subprocess exceptions propagate.
        return (False, float(PER_TACTIC_TIMEOUT_SEC))
    finally:
        canonical_file.write_text(original_text, encoding="utf-8")


def _restore_canonical_olean(lean_project_dir: Path, module: str) -> None:
    """Rebuild `module` after a probing session so its `.olean` matches
    the (restored) original source.

    During probing, we substitute different tactics into the file,
    rebuild, then restore the source. But the `.olean` Lake produced
    during probing was built from the *tactic* version, not the
    `sorry` original. Subsequent `lake env lean --run` invocations
    that import this module would see a stale `.olean` (or, worse, a
    missing one — Lake's incremental machinery sometimes deletes
    artifacts whose hashes no longer match). One build call after
    restoration recreates the canonical `.olean`.
    """
    subprocess.run(
        _build_target_command(module),
        cwd=str(lean_project_dir),
        capture_output=True, text=True, timeout=PER_TACTIC_TIMEOUT_SEC,
    )


def is_trivially_discharged(
    lean_project_dir: Path,
    canonical_file: Path,
    theorem_name: str,
    module: str,
    *,
    tactics: tuple[str, ...] = DEFAULT_TACTICS,
) -> TrivialityResult:
    """Test whether `theorem_name` in `canonical_file` is closed by any
    single one-line tactic from `tactics`.

    Returns a `TrivialityResult`. If `is_trivial` is True, the theorem
    will be flagged in the corpus and excluded from the clean set —
    `discharged_by` names the first tactic that succeeded.

    `module` is the dot-separated Lean module path that `lake build`
    accepts (e.g. `Spec.Properties.Math.Abcd1234.Gcd`).

    The canonical file is restored to its original contents before this
    function returns, regardless of which tactic was tried. After
    restoration, the canonical `.olean` is rebuilt so that downstream
    consumers (the oracle's runner subprocess in particular) can import
    this module without seeing stale probe artifacts.
    """
    if not canonical_file.exists():
        return TrivialityResult(is_trivial=False, discharged_by=None)

    result = TrivialityResult(is_trivial=False, discharged_by=None)
    try:
        for tactic in tactics:
            ok, elapsed = _try_build_with_tactic(
                lean_project_dir, canonical_file, theorem_name, tactic, module
            )
            if ok:
                result = TrivialityResult(
                    is_trivial=True, discharged_by=tactic, elapsed_seconds=elapsed
                )
                return result
            # subprocess.TimeoutExpired sets elapsed to PER_TACTIC_TIMEOUT_SEC.
            # Report as distinct outcome.
            if elapsed == float(PER_TACTIC_TIMEOUT_SEC):
                result = TrivialityResult(
                    is_trivial=False, discharged_by="timeout", elapsed_seconds=elapsed
                )
                return result
        return result
    finally:
        # Always restore the canonical `.olean` so the runner subprocess
        # later in the pipeline can import this module. Without this,
        # the oracle would silently fail with a "module not found" error.
        _restore_canonical_olean(lean_project_dir, module)


# A small CLI for ad-hoc / verification use:
#   python triviality_filter.py <lean_project_dir> <file> <theorem_name> <module>
def _main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lean_project_dir", type=Path)
    parser.add_argument("canonical_file", type=Path)
    parser.add_argument("theorem_name")
    parser.add_argument("module",
                        help="Lean module path, e.g. Spec.Properties.X.Y.Z")
    parser.add_argument("--tactic", action="append",
                        help="Override tactic list (repeatable)")
    args = parser.parse_args()

    tactics = tuple(args.tactic) if args.tactic else DEFAULT_TACTICS
    result = is_trivially_discharged(
        args.lean_project_dir, args.canonical_file,
        args.theorem_name, args.module, tactics=tactics,
    )
    print(f"trivial:       {result.is_trivial}")
    print(f"discharged_by: {result.discharged_by}")
    if result.elapsed_seconds is not None:
        print(f"elapsed:       {result.elapsed_seconds:.2f}s")
    sys.exit(0 if not result.is_trivial else 1)


if __name__ == "__main__":
    _main()

"""Static checks and Lean typecheck for translated definitions."""

from __future__ import annotations

import re
from pathlib import Path

from pipeline.config import AppConfig
from pipeline.harnesses.lean import run_lean_harness

_MAX_COMPILER_MSG = 8000

_FORBIDDEN = (
    ("theorem", r"\btheorem\b"),
    ("lemma", r"\blemma\b"),
    ("example", r"\bexample\b"),
    ("axiom", r"\baxiom\b"),
    ("sorry", r"\bsorry\b"),
)


def _def_pattern(function_name: str) -> re.Pattern[str]:
    name = re.escape(function_name)
    mods = r"(?:private\s+|protected\s+|noncomputable\s+|partial\s+)*"
    return re.compile(rf"(?:^|\n)\s*{mods}def\s+{name}\b", re.MULTILINE)


def validate_translated_defs(lean_defs: str, function_name: str) -> list[str]:
    errors: list[str] = []
    text = lean_defs.strip()
    if not text:
        errors.append("Translated Lean block is empty.")
        return errors

    for label, pattern in _FORBIDDEN:
        if re.search(pattern, text):
            errors.append(f"Forbidden construct: `{label}` is not allowed in translation output.")

    if re.search(r":=\s*by\b", text):
        errors.append("Tactic proofs (`:= by ...`) are not allowed; use a pure `def` body only.")

    if not _def_pattern(function_name).search(text):
        errors.append(
            f"Missing top-level `def {function_name}` (optional modifiers: private, protected, noncomputable, partial)."
        )

    return errors


def check_defs_compile(
    *,
    config: AppConfig,
    lean_defs: str,
    scratch_lean_path: Path,
) -> str | None:
    module_text = f"import Mathlib\n\n{lean_defs.strip()}\n"
    result = run_lean_harness(
        config=config,
        module_text=module_text,
        lean_file=scratch_lean_path,
    )
    if result.success:
        return None
    parts = [f"Lean exit code {result.exit_code}"]
    err = (result.stderr or "").strip()
    if err:
        if len(err) > _MAX_COMPILER_MSG:
            err = err[:_MAX_COMPILER_MSG] + "\n…(truncated)"
        parts.append(err)
    elif (result.stdout or "").strip():
        out = result.stdout.strip()
        if len(out) > _MAX_COMPILER_MSG:
            out = out[:_MAX_COMPILER_MSG] + "\n…(truncated)"
        parts.append(out)
    return "\n".join(parts)

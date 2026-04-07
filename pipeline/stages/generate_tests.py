"""Stage: generate paired Lean #eval and C test lines (with validation retry loop)."""

from __future__ import annotations

import re
from pathlib import Path

from pipeline.generate_tests_validate import validate_paired_test_arguments
from pipeline.llm_parse import lean_fence_then_c_fence
from pipeline.model_client import ModelClient
from pipeline.prompts.generate_tests import generate_tests_prompt, generate_tests_repair_prompt
from pipeline.types import GenerateTestsResult


def _lean_eval_lines(lean_fence: str) -> list[str]:
    lines: list[str] = []
    for line in lean_fence.splitlines():
        s = line.strip()
        if s.startswith("#eval"):
            lines.append(s)
    return lines


def _extract_main_body(text: str) -> list[str] | None:
    """Find the first main() function in C text and return its body as statement lines.

    Returns None if no main() is found or the braces are unbalanced.
    """
    m = re.search(r"\bmain\s*\(", text)
    if not m:
        return None
    rest = text[m.start():]
    open_pos = rest.find("{")
    if open_pos < 0:
        return None
    depth = 0
    close_pos = None
    for i, ch in enumerate(rest[open_pos:], start=open_pos):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                close_pos = i
                break
    if close_pos is None:
        return None
    body_text = rest[open_pos + 1 : close_pos]
    result: list[str] = []
    for line in body_text.splitlines():
        s = line.strip()
        if not s or s.startswith("//"):
            continue
        if re.match(r"^return\s*(0\s*)?;$", s):
            continue
        result.append(s)
    return result or None


def _c_body_lines(c_fence: str) -> list[str]:
    """Return the body statements from a C fence block.

    If the block looks like a full C program (contains preprocessor directives
    or a main() definition), extract only the body of main() so that
    build_c_program() can safely wrap it in its own main().
    """
    stripped = [line.strip() for line in c_fence.splitlines()]
    has_preprocessor = any(s.startswith("#") for s in stripped if s)
    has_main = any(re.search(r"\bmain\s*\(", s) for s in stripped if s)

    if has_preprocessor or has_main:
        # Remove preprocessor lines, then try to extract main() body.
        no_pp = "\n".join(s for s in stripped if s and not s.startswith("#"))
        body = _extract_main_body(no_pp)
        if body:
            return body
        # Fallback: return non-empty, non-comment, non-preprocessor lines.
        return [s for s in stripped if s and not s.startswith("//") and not s.startswith("#")]

    return [s for s in stripped if s and not s.startswith("//")]


def run_generate_tests(
    *,
    tests_client: ModelClient,
    c_source: str,
    lean_defs: str,
    function_name: str,
    run_dir: Path,
    max_attempts: int = 3,
    initial_errors: list[str] | None = None,
) -> GenerateTestsResult:
    """Generate paired Lean/C test lines, retrying on validation errors.

    ``initial_errors`` seeds the first attempt with repair context (e.g. errors
    from a previous C harness run) so the model starts in repair mode.
    """
    last_raw = ""
    last_errors: list[str] = list(initial_errors) if initial_errors else []

    for attempt in range(max_attempts):
        if attempt == 0 and not last_errors:
            messages = generate_tests_prompt(
                c_source=c_source,
                lean_defs=lean_defs,
                function_name=function_name,
            )
        else:
            messages = generate_tests_repair_prompt(
                c_source=c_source,
                lean_defs=lean_defs,
                function_name=function_name,
                previous_output=last_raw,
                errors=last_errors,
            )

        raw = tests_client.complete(messages, stage=f"generate_tests_{attempt}")
        last_raw = raw
        (run_dir / "stage_generate_tests_raw.txt").write_text(raw, encoding="utf-8")

        lean_fence, c_fence = lean_fence_then_c_fence(raw)
        if not lean_fence or not c_fence:
            last_errors = ["Expected both ```lean and ```c fenced blocks in order."]
            if attempt + 1 < max_attempts:
                continue
            return GenerateTestsResult(
                success=False,
                lean_eval_blocks=[],
                c_assert_lines=[],
                raw_response=raw,
                error_message=last_errors[0],
            )

        eval_lines = _lean_eval_lines(lean_fence)
        c_lines = _c_body_lines(c_fence)
        if not eval_lines or not c_lines:
            last_errors = ["Parsed empty #eval or C lines from fences."]
            if attempt + 1 < max_attempts:
                continue
            return GenerateTestsResult(
                success=False,
                lean_eval_blocks=eval_lines,
                c_assert_lines=c_lines,
                raw_response=raw,
                error_message=last_errors[0],
            )

        pair_errors = validate_paired_test_arguments(
            lean_eval_lines=eval_lines,
            c_lines=c_lines,
            function_name=function_name,
        )
        if pair_errors:
            last_errors = pair_errors
            (run_dir / "stage_generate_tests_validation.txt").write_text(
                "\n".join(pair_errors) + "\n", encoding="utf-8"
            )
            if attempt + 1 < max_attempts:
                continue
            return GenerateTestsResult(
                success=False,
                lean_eval_blocks=eval_lines,
                c_assert_lines=c_lines,
                raw_response=raw,
                error_message="Lean/C test arguments do not match: " + " | ".join(pair_errors),
            )

        return GenerateTestsResult(
            success=True,
            lean_eval_blocks=eval_lines,
            c_assert_lines=c_lines,
            raw_response=raw,
            error_message=None,
        )

    # Should not reach here, but satisfy the type checker.
    return GenerateTestsResult(
        success=False,
        lean_eval_blocks=[],
        c_assert_lines=[],
        raw_response=last_raw,
        error_message="generate_tests exhausted all attempts.",
    )

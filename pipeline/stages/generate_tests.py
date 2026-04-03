"""Stage: generate paired Lean #eval and C test lines."""

from __future__ import annotations

from pathlib import Path

from pipeline.generate_tests_validate import validate_paired_test_arguments
from pipeline.llm_parse import lean_fence_then_c_fence
from pipeline.model_client import ModelClient
from pipeline.prompts.generate_tests import generate_tests_prompt
from pipeline.types import GenerateTestsResult


def _lean_eval_lines(lean_fence: str) -> list[str]:
    lines: list[str] = []
    for line in lean_fence.splitlines():
        s = line.strip()
        if s.startswith("#eval"):
            lines.append(s)
    return lines


def _c_body_lines(c_fence: str) -> list[str]:
    lines: list[str] = []
    for line in c_fence.splitlines():
        s = line.strip()
        if not s or s.startswith("//"):
            continue
        lines.append(s)
    return lines


def run_generate_tests(
    *,
    tests_client: ModelClient,
    c_source: str,
    lean_defs: str,
    function_name: str,
    run_dir: Path,
) -> GenerateTestsResult:
    messages = generate_tests_prompt(
        c_source=c_source,
        lean_defs=lean_defs,
        function_name=function_name,
    )
    raw = tests_client.complete(messages, stage="generate_tests")
    (run_dir / "stage_generate_tests_raw.txt").write_text(raw, encoding="utf-8")

    lean_fence, c_fence = lean_fence_then_c_fence(raw)
    if not lean_fence or not c_fence:
        return GenerateTestsResult(
            success=False,
            lean_eval_blocks=[],
            c_assert_lines=[],
            raw_response=raw,
            error_message="Expected both ```lean and ```c fenced blocks in order.",
        )

    eval_lines = _lean_eval_lines(lean_fence)
    c_lines = _c_body_lines(c_fence)
    if not eval_lines or not c_lines:
        return GenerateTestsResult(
            success=False,
            lean_eval_blocks=eval_lines,
            c_assert_lines=c_lines,
            raw_response=raw,
            error_message="Parsed empty #eval or C lines from fences.",
        )

    pair_errors = validate_paired_test_arguments(
        lean_eval_lines=eval_lines,
        c_lines=c_lines,
        function_name=function_name,
    )
    if pair_errors:
        (run_dir / "stage_generate_tests_validation.txt").write_text(
            "\n".join(pair_errors) + "\n", encoding="utf-8"
        )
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

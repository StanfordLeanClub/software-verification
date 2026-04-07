"""Stage: generate correctness-decomposition theorem statements with sorry."""

from __future__ import annotations

from pathlib import Path

from pipeline.llm_parse import (
    first_lean_codeblock,
    strip_leading_duplicate_function_def,
    truncate_lean_theorems,
)
from pipeline.model_client import ModelClient
from pipeline.prompts.generate_theorems import (
    generate_theorems_prompt,
    generate_theorems_repair_prompt,
)
from pipeline.types import GenerateTheoremsResult


def run_generate_theorems(
    *,
    client: ModelClient,
    c_source: str,
    lean_defs: str,
    function_name: str,
    run_dir: Path,
    max_theorems: int,
    max_attempts: int = 2,
) -> GenerateTheoremsResult:
    last_raw = ""
    last_errors: list[str] = []

    for attempt in range(max_attempts):
        if attempt == 0:
            messages = generate_theorems_prompt(
                c_source=c_source,
                lean_defs=lean_defs,
                function_name=function_name,
                max_theorems=max_theorems,
            )
        else:
            messages = generate_theorems_repair_prompt(
                c_source=c_source,
                lean_defs=lean_defs,
                function_name=function_name,
                max_theorems=max_theorems,
                previous_output=last_raw,
                errors=last_errors,
            )

        raw = client.complete(messages, stage=f"generate_theorems_{attempt}")
        last_raw = raw
        (run_dir / "stage_generate_theorems_raw.txt").write_text(raw, encoding="utf-8")

        lean = first_lean_codeblock(raw)
        if not lean:
            last_errors = ["No ```lean / ```lean4 fenced block found in model output."]
            if attempt + 1 < max_attempts:
                continue
            return GenerateTheoremsResult(
                success=False,
                theorem_lean="",
                raw_response=raw,
                error_message=last_errors[0],
            )

        lean = truncate_lean_theorems(lean, max_theorems)
        lean = strip_leading_duplicate_function_def(lean, function_name)

        if "theorem" not in lean and "lemma" not in lean:
            last_errors = ["Expected at least one theorem or lemma declaration."]
            if attempt + 1 < max_attempts:
                continue
            return GenerateTheoremsResult(
                success=False,
                theorem_lean=lean.strip(),
                raw_response=raw,
                error_message=last_errors[0],
            )

        return GenerateTheoremsResult(
            success=True,
            theorem_lean=lean.strip(),
            raw_response=raw,
            error_message=None,
        )

    # Should not reach here, but satisfy the type checker.
    return GenerateTheoremsResult(
        success=False,
        theorem_lean="",
        raw_response=last_raw,
        error_message="generate_theorems exhausted all attempts.",
    )

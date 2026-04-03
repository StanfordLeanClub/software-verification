"""Stage: C → Lean definitions via LLM (with validation and repair loop)."""

from __future__ import annotations

from pathlib import Path

from pipeline.config import AppConfig
from pipeline.llm_parse import first_lean_codeblock
from pipeline.model_client import ModelClient
from pipeline.prompts.translate import translate_prompt, translate_repair_prompt
from pipeline.translate_validate import check_defs_compile, validate_translated_defs
from pipeline.types import TranslateResult


def run_translate(
    *,
    client: ModelClient,
    config: AppConfig,
    c_source: str,
    function_name: str,
    run_dir: Path,
    max_translate_attempts: int,
) -> TranslateResult:
    scratch_path = run_dir / "translate_scratch.lean"
    error_log_lines: list[str] = []
    last_raw = ""
    last_errors: list[str] = []

    for attempt in range(max_translate_attempts):
        if attempt == 0:
            messages = translate_prompt(c_source=c_source, function_name=function_name)
        else:
            numbered = "\n".join(f"{i + 1}. {e}" for i, e in enumerate(last_errors))
            messages = translate_repair_prompt(
                c_source=c_source,
                function_name=function_name,
                previous_model_output=last_raw,
                errors_numbered=numbered,
            )

        raw = client.complete(messages, stage="translate")
        last_raw = raw
        (run_dir / "stage_translate_raw.txt").write_text(raw, encoding="utf-8")

        lean = first_lean_codeblock(raw)
        if not lean:
            last_errors = [
                "No ```lean or ```lean4 fenced block found, or the fenced body was empty."
            ]
            error_log_lines.append(
                f"--- translate attempt {attempt + 1}/{max_translate_attempts} ---"
            )
            error_log_lines.extend(last_errors)
            error_log_lines.append("")
            continue

        static_errors = validate_translated_defs(lean, function_name)
        if static_errors:
            last_errors = static_errors
            error_log_lines.append(
                f"--- translate attempt {attempt + 1}/{max_translate_attempts} (static validation) ---"
            )
            error_log_lines.extend(last_errors)
            error_log_lines.append("")
            continue

        compile_err = check_defs_compile(
            config=config, lean_defs=lean, scratch_lean_path=scratch_path
        )
        if compile_err:
            last_errors = [compile_err]
            error_log_lines.append(
                f"--- translate attempt {attempt + 1}/{max_translate_attempts} (Lean compiler) ---"
            )
            error_log_lines.append(compile_err)
            error_log_lines.append("")
            continue

        if error_log_lines:
            error_log_lines.append("--- recovered before exhausting attempts ---")
            (run_dir / "stage_translate_errors.log").write_text(
                "\n".join(error_log_lines).strip() + "\n", encoding="utf-8"
            )
        return TranslateResult(
            success=True,
            lean_defs=lean.strip(),
            raw_response=raw,
            error_message=None,
        )

    if error_log_lines:
        (run_dir / "stage_translate_errors.log").write_text(
            "\n".join(error_log_lines).strip() + "\n", encoding="utf-8"
        )

    summary = "; ".join(last_errors) if last_errors else "unknown failure"
    return TranslateResult(
        success=False,
        lean_defs="",
        raw_response=last_raw,
        error_message=(
            f"Translate failed after {max_translate_attempts} attempt(s). Last errors: {summary}"
        ),
    )

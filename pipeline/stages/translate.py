"""Stage: C → Lean definitions via LLM (with lean_check tool use and fallback repair)."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from pipeline.config import AppConfig
from pipeline.lean_tool import LEAN_CHECK_SCHEMA, make_lean_check_handler
from pipeline.llm_parse import lean_fences_in_order
from pipeline.model_client import ModelClient
from pipeline.prompts.translate import translate_prompt, translate_repair_prompt
from pipeline.translate_validate import check_defs_compile, validate_translated_defs
from pipeline.types import TranslateResult

_TRANSLATE_LOG = "translate_stage.log"


def _utc_ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _short_preview(text: str, max_len: int = 320) -> str:
    one_line = " ".join(text.split())
    if len(one_line) <= max_len:
        return one_line
    return one_line[: max_len - 3] + "..."


def _translate_log(run_dir: Path, message: str, *, also_print: bool = True) -> None:
    line = f"[{_utc_ts()}] {message}"
    if also_print:
        print(f"[translate] {line}", flush=True)
    path = run_dir / _TRANSLATE_LOG
    with path.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _best_lean(raw: str, function_name: str) -> str | None:
    """Pick the best Lean fence from a raw LLM response.

    Prefer the last fence that passes static validation; fall back to the last
    fence overall if none pass static checks.
    """
    fences = lean_fences_in_order(raw)
    if not fences:
        return None
    for body in reversed(fences):
        if not validate_translated_defs(body, function_name):
            return body
    return fences[-1]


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

    (run_dir / _TRANSLATE_LOG).write_text("", encoding="utf-8")
    _translate_log(
        run_dir,
        f"start function={function_name!r} max_attempts={max_translate_attempts} "
        f"scratch={scratch_path.name}",
    )

    lean_check_handler = make_lean_check_handler(config, scratch_path)
    tool_budget = config.limits.max_translate_tool_calls

    for attempt in range(max_translate_attempts):
        phase = "initial" if attempt == 0 else "repair"
        _translate_log(
            run_dir,
            f"attempt {attempt + 1}/{max_translate_attempts} ({phase}): calling LLM …",
        )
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
            _translate_log(
                run_dir,
                f"repair context: {len(last_errors)} error(s) from previous step; "
                f"preview: {_short_preview('; '.join(last_errors))}",
            )

        t0 = time.perf_counter()
        raw = client.complete_with_tools(
            messages,
            tools=[LEAN_CHECK_SCHEMA],
            tool_handlers={"lean_check": lean_check_handler},
            stage=f"translate_{attempt}",
            max_tool_rounds=tool_budget,
        )
        llm_s = time.perf_counter() - t0
        last_raw = raw
        (run_dir / "stage_translate_raw.txt").write_text(raw, encoding="utf-8")
        _translate_log(
            run_dir,
            f"LLM returned in {llm_s:.1f}s; raw length {len(raw)} chars; "
            f"wrote stage_translate_raw.txt",
        )

        lean = _best_lean(raw, function_name)

        if not lean:
            last_errors = [
                "No ```lean or ```lean4 fenced block found, or the fenced body was empty."
            ]
            _translate_log(run_dir, "parse: no non-empty ```lean/```lean4 fence — will retry")
            error_log_lines.append(
                f"--- translate attempt {attempt + 1}/{max_translate_attempts} ---"
            )
            error_log_lines.extend(last_errors)
            error_log_lines.append("")
            continue

        lean_lines = lean.count("\n") + 1
        fences = lean_fences_in_order(raw)
        chosen_idx = fences.index(lean) + 1 if lean in fences else len(fences)
        _translate_log(
            run_dir,
            f"parse: using Lean fence {chosen_idx}/{len(fences)} "
            f"({len(lean)} chars, ~{lean_lines} lines)",
        )

        static_errors = validate_translated_defs(lean, function_name)
        if static_errors:
            last_errors = static_errors
            for i, err in enumerate(static_errors, start=1):
                _translate_log(run_dir, f"static validation error {i}: {err}")
            _translate_log(run_dir, "static validation failed — will retry")
            error_log_lines.append(
                f"--- translate attempt {attempt + 1}/{max_translate_attempts} (static validation) ---"
            )
            error_log_lines.extend(last_errors)
            error_log_lines.append("")
            continue

        _translate_log(run_dir, "static validation OK")
        _translate_log(run_dir, f"Lean compile check via {scratch_path.name} …")
        t1 = time.perf_counter()
        compile_err = check_defs_compile(
            config=config, lean_defs=lean, scratch_lean_path=scratch_path
        )
        compile_s = time.perf_counter() - t1
        if compile_err:
            last_errors = [compile_err]
            _translate_log(
                run_dir,
                f"Lean compile failed after {compile_s:.1f}s; message preview: {_short_preview(compile_err)}",
            )
            _translate_log(run_dir, "--- full compiler message (file log) ---", also_print=False)
            for log_line in compile_err.splitlines():
                _translate_log(run_dir, log_line, also_print=False)
            _translate_log(run_dir, "--- end compiler message ---", also_print=False)
            print(
                f"[translate] [{_utc_ts()}] (see full stderr in {run_dir / _TRANSLATE_LOG})",
                flush=True,
            )
            error_log_lines.append(
                f"--- translate attempt {attempt + 1}/{max_translate_attempts} (Lean compiler) ---"
            )
            error_log_lines.append(compile_err)
            error_log_lines.append("")
            continue

        _translate_log(run_dir, f"Lean compile OK ({compile_s:.1f}s)")
        if error_log_lines:
            error_log_lines.append("--- recovered before exhausting attempts ---")
            (run_dir / "stage_translate_errors.log").write_text(
                "\n".join(error_log_lines).strip() + "\n", encoding="utf-8"
            )
        _translate_log(run_dir, "success — translation accepted")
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
    _translate_log(
        run_dir,
        f"FAILED after {max_translate_attempts} attempt(s). Last: {_short_preview(summary)}",
    )
    return TranslateResult(
        success=False,
        lean_defs="",
        raw_response=last_raw,
        error_message=(
            f"Translate failed after {max_translate_attempts} attempt(s). Last errors: {summary}"
        ),
    )

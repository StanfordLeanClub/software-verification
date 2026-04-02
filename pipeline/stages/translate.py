"""Stage: C → Lean definitions via LLM."""

from __future__ import annotations

from pathlib import Path

from pipeline.llm_parse import first_fence
from pipeline.model_client import ModelClient
from pipeline.prompts.translate import translate_prompt
from pipeline.types import TranslateResult


def run_translate(
    *,
    client: ModelClient,
    c_source: str,
    function_name: str,
    run_dir: Path,
) -> TranslateResult:
    messages = translate_prompt(c_source=c_source, function_name=function_name)
    raw = client.complete(messages, stage="translate")
    (run_dir / "stage_translate_raw.txt").write_text(raw, encoding="utf-8")
    lean = first_fence(raw, "lean")
    if not lean:
        return TranslateResult(
            success=False,
            lean_defs="",
            raw_response=raw,
            error_message="No ```lean fenced block found in model output.",
        )
    return TranslateResult(
        success=True,
        lean_defs=lean.strip(),
        raw_response=raw,
        error_message=None,
    )

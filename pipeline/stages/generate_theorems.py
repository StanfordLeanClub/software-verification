"""Stage: generate theorem statements with sorry."""

from __future__ import annotations

from pathlib import Path

from pipeline.llm_parse import first_lean_codeblock, truncate_lean_theorems
from pipeline.model_client import ModelClient
from pipeline.prompts.generate_theorems import generate_theorems_prompt
from pipeline.types import GenerateTheoremsResult


def run_generate_theorems(
    *,
    client: ModelClient,
    lean_defs: str,
    function_name: str,
    run_dir: Path,
    max_theorems: int,
) -> GenerateTheoremsResult:
    messages = generate_theorems_prompt(
        lean_defs=lean_defs,
        function_name=function_name,
        max_theorems=max_theorems,
    )
    raw = client.complete(messages, stage="generate_theorems")
    (run_dir / "stage_generate_theorems_raw.txt").write_text(raw, encoding="utf-8")
    lean = first_lean_codeblock(raw)
    if not lean:
        return GenerateTheoremsResult(
            success=False,
            theorem_lean="",
            raw_response=raw,
            error_message="No ```lean / ```lean4 fenced block found in model output.",
        )
    lean = truncate_lean_theorems(lean, max_theorems)
    if "theorem" not in lean and "lemma" not in lean:
        return GenerateTheoremsResult(
            success=False,
            theorem_lean=lean.strip(),
            raw_response=raw,
            error_message="Expected at least one theorem or lemma declaration.",
        )
    return GenerateTheoremsResult(
        success=True,
        theorem_lean=lean.strip(),
        raw_response=raw,
        error_message=None,
    )

"""
Software verification training pipeline — MVP orchestrator
==========================================================

Data flow
---------
1. C snippets are read from `paths.c_sources_dir` (overridable with `--c-dir`); function name
   defaults to each file's stem, or `--function` for all files.
2. TranslateResult (lean_defs) feeds generate_tests together with C source.
3. GenerateTestsResult (lean_eval_blocks, c_assert_lines) and TranslateResult feed
   generate_theorems (theorems only need lean_defs).
4. Assembly (this module) builds:
   - a full Lean module: import Mathlib, definitions, #eval lines, then theorem block;
   - a C program: includes + user C + main() with generated lines.
5. Harnesses run in parallel logically: Lean `lake env lean` and gcc; both must succeed.
6. CrossCheckResult compares RESULT lines from Lean stdout vs C stdout (trimmed, in order).
7. ProveResult: proving loop merges `theorem`/`lemma` text from the prove-model LLM (per-name,
   preferring the last ```lean fence that contains each name, with earlier fences as fallback) while
   keeping the prefix through `/-! Generated theorems -/` fixed, then reports how many theorems are
   non-stub (not `by sorry`) vs total. Full success requires `lake env lean` to succeed with no
   remaining `sorry` (within the configured prove tool budget).

Structured results (see pipeline/types.py)
------------------------------------------
- TranslateResult: success, lean_defs, raw_response, error_message?
- GenerateTestsResult: success, lean_eval_blocks, c_assert_lines, raw_response, error_message?
- GenerateTheoremsResult: success, theorem_lean, raw_response, error_message?
- HarnessResult: success, stdout, stderr, exit_code, artifact_path?, parsed_lines
- CrossCheckResult: success, lean_stdout, c_stdout, mismatch_detail?
- ProveIterationResult: iteration, lean_module, harness_success, sorry_remaining,
  compiler_messages
- ProveResult: success, iterations_used (LLM rounds consumed), final_lean_path?, history,
  error_message?, theorems_total, theorems_proved (no stub sorry), lean_harness_ok

Test agreement protocol
-----------------------
Each generated test prints one line: RESULT <id> <int> with matching ids on both sides.
Lean uses #eval with IO.println; C uses printf (and may assert the same values).

Configuration
-------------
All runtime knobs live in pipeline/config.yaml (loaded via pipeline.config.load_config).
Set ``model_profile`` to a key under ``model_profiles`` to swap the main/prove OpenAI-compatible
endpoint in one place (e.g. leanstral vs local Goedel); optional ``--model-profile NAME`` overrides YAML.
Non-empty ``prove_model`` may set ``reasoning_effort`` (``high`` / ``none``) for Mistral-style chat
completions; omit it for local servers that reject unknown JSON fields.
Optional `generate_tests_model` overrides the endpoint for generate_tests and generate_theorems;
omit it to use the main `model` (same as translate).
`limits.max_generated_theorems` caps how many `theorem`/`lemma` declarations are requested and kept
from the generate_theorems stage (prompt + truncation after the first Lean fence).
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from pipeline.config import AppConfig, ModelConfig, load_config
from pipeline.harnesses.c import run_c_harness
from pipeline.harnesses.lean import run_lean_harness
from pipeline.model_client import ModelClient
from pipeline.stages.generate_tests import run_generate_tests
from pipeline.stages.generate_theorems import run_generate_theorems
from pipeline.stages.prove import run_prove_loop
from pipeline.stages.translate import run_translate
from pipeline.llm_parse import GENERATED_THEOREMS_MARKER
from pipeline.types import CrossCheckResult, HarnessResult


def _new_run_dir(results_base: Path) -> Path:
    results_base.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = results_base / f"run_{stamp}"
    run_dir.mkdir(parents=False, exist_ok=False)
    return run_dir


def _case_id(c_root: Path, c_file: Path) -> str:
    try:
        rel = c_file.resolve().relative_to(c_root.resolve())
    except ValueError:
        return c_file.stem
    return "__".join(rel.with_suffix("").parts)


def _discover_c_files(c_dir: Path, *, recursive: bool) -> list[Path]:
    c_dir = c_dir.resolve()
    if not c_dir.is_dir():
        return []
    pattern = "**/*.c" if recursive else "*.c"
    return sorted(c_dir.glob(pattern))


def build_lean_module(
    *,
    lean_defs: str,
    lean_eval_blocks: list[str],
    theorem_lean: str,
) -> str:
    parts: list[str] = [
        "import Mathlib",
        "",
        lean_defs.strip(),
        "",
        "/-! Generated #eval tests -/",
    ]
    for line in lean_eval_blocks:
        parts.append(line.strip())
    parts.extend(["", GENERATED_THEOREMS_MARKER, theorem_lean.strip(), ""])
    return "\n".join(parts)


def build_c_program(*, c_source: str, c_assert_lines: list[str]) -> str:
    body = "\n    ".join(x.strip() for x in c_assert_lines)
    return (
        "#include <stdio.h>\n"
        "#include <stdlib.h>\n"
        "#include <assert.h>\n"
        "\n"
        f"{c_source.strip()}\n"
        "\n"
        "int main(void) {\n"
        f"    {body}\n"
        "    return 0;\n"
        "}\n"
    )


def cross_check_tests(lean_h: HarnessResult, c_h: HarnessResult) -> CrossCheckResult:
    lt = [x.strip() for x in lean_h.parsed_lines]
    ct = [x.strip() for x in c_h.parsed_lines]
    if lt == ct:
        return CrossCheckResult(True, lean_h.stdout, c_h.stdout, None)
    return CrossCheckResult(
        False,
        lean_h.stdout,
        c_h.stdout,
        f"RESULT lines differ.\nlean={lt!r}\nc   ={ct!r}",
    )


def run_single_c_case(
    *,
    config: AppConfig,
    client: ModelClient,
    tests_client: ModelClient,
    prove_client: ModelClient,
    run_dir: Path,
    c_root: Path,
    c_file: Path,
    function_name: str,
) -> int:
    case_dir = run_dir / "cases" / _case_id(c_root, c_file)
    case_dir.mkdir(parents=True, exist_ok=True)

    c_src = c_file.read_text(encoding="utf-8")
    (case_dir / "input.c").write_text(c_src, encoding="utf-8")

    print(f"[pipeline] Case {_case_id(c_root, c_file)!r} (function {function_name!r}) …")

    print("[stage] translate …")
    tr = run_translate(
        client=client,
        config=config,
        c_source=c_src,
        function_name=function_name,
        run_dir=case_dir,
        max_translate_attempts=config.limits.max_translate_attempts,
    )
    if not tr.success:
        print(f"[stage] translate FAILED: {tr.error_message}")
        return 1
    print("[stage] translate OK")
    (case_dir / "translated_defs.lean").write_text(tr.lean_defs, encoding="utf-8")

    print("[stage] generate_theorems …")
    thr = run_generate_theorems(
        client=tests_client,
        c_source=c_src,
        lean_defs=tr.lean_defs,
        function_name=function_name,
        run_dir=case_dir,
        max_theorems=config.limits.max_generated_theorems,
    )
    if not thr.success:
        print(f"[stage] generate_theorems FAILED: {thr.error_message}")
        return 1
    print("[stage] generate_theorems OK")

    # Test generation + harness loop.
    # If the C harness fails due to formatting errors in the generated test code
    # (e.g. boilerplate left in, wrong argument style), we feed the compiler
    # error back into generate_tests and retry.  Translation failures (Lean
    # harness errors) are not retried here — those indicate a faithfulness issue.
    c_repair_errors: list[str] = []
    gr = None
    lean_h = None
    c_h = None
    c_prog = ""
    lean_path = case_dir / "verify.lean"
    lean_module = ""
    c_build = case_dir / "test.c"
    exe_path = case_dir / "test_bin"
    max_c_attempts = config.limits.max_c_harness_repair_attempts + 1

    for c_attempt in range(max_c_attempts):
        label = "[stage] generate_tests …" if c_attempt == 0 else f"[stage] generate_tests (C repair {c_attempt}) …"
        print(label)
        gr = run_generate_tests(
            tests_client=tests_client,
            c_source=c_src,
            lean_defs=tr.lean_defs,
            function_name=function_name,
            run_dir=case_dir,
            max_attempts=config.limits.max_generate_tests_attempts,
            initial_errors=c_repair_errors if c_repair_errors else None,
        )
        if not gr.success:
            print(f"[stage] generate_tests FAILED: {gr.error_message}")
            return 1
        print("[stage] generate_tests OK")

        lean_module = build_lean_module(
            lean_defs=tr.lean_defs,
            lean_eval_blocks=gr.lean_eval_blocks,
            theorem_lean=thr.theorem_lean,
        )
        if c_attempt == 0:
            (case_dir / "module_before_prove.lean").write_text(lean_module, encoding="utf-8")

        print("[harness] Lean (tests + sorry theorems) …")
        lean_h = run_lean_harness(config=config, module_text=lean_module, lean_file=lean_path)
        if not lean_h.success:
            print("[harness] Lean FAILED")
            print(lean_h.stderr or lean_h.stdout)
            return 1
        print("[harness] Lean OK")

        c_prog = build_c_program(c_source=c_src, c_assert_lines=gr.c_assert_lines)
        print("[harness] C compile & run …")
        c_h = run_c_harness(config=config, c_source=c_prog, c_file=c_build, exe_path=exe_path)
        if c_h.success:
            break

        c_err = (c_h.stderr or c_h.stdout or "").strip()
        if c_attempt + 1 < max_c_attempts:
            print(f"[harness] C attempt {c_attempt + 1} FAILED — retrying test generation …")
            print(c_err)
            c_repair_errors = [
                f"The generated C test statements failed to compile or run:\n{c_err}\n\n"
                "Fix the C block: it must contain ONLY bare printf/assert statements with "
                "inline integer literals. No #include directives, no function definitions, "
                "no main() wrapper, no variable declarations."
            ]
        else:
            print("[harness] C FAILED")
            print(c_err)
            return 1

    assert gr is not None and lean_h is not None and c_h is not None

    print("[harness] C OK")

    print("[stage] cross_check RESULT lines …")
    cc = cross_check_tests(lean_h, c_h)
    if not cc.success:
        print(f"[stage] cross_check FAILED: {cc.mismatch_detail}")
        return 1
    print("[stage] cross_check OK")

    print("[stage] prove loop …")
    pr = run_prove_loop(
        prove_client=prove_client,
        config=config,
        initial_module=lean_module,
        run_dir=case_dir,
        lean_file=case_dir / "verify_proved.lean",
    )
    ratio = (
        f"{pr.theorems_proved}/{pr.theorems_total}"
        if pr.theorems_total
        else "—/—"
    )
    if pr.success:
        print(
            f"[stage] prove OK — theorems {ratio} complete, Lean harness OK "
            f"(LLM merges: {pr.iterations_used})"
        )
    else:
        harness_note = "Lean harness OK" if pr.lean_harness_ok else "Lean harness FAILED"
        print(
            f"[stage] prove FAILED — theorems {ratio} without stub sorry; {harness_note}"
        )
        if pr.error_message:
            print(f"[stage] prove detail: {pr.error_message}")
        return 1

    final_lean = pr.history[-1].lean_module if pr.history else lean_module
    (case_dir / "final.lean").write_text(final_lean, encoding="utf-8")
    (case_dir / "final.c").write_text(c_prog, encoding="utf-8")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="C → Lean verification pipeline MVP")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to config.yaml (default: pipeline/config.yaml next to this file)",
    )
    parser.add_argument(
        "--model-profile",
        dest="model_profile",
        default=None,
        metavar="NAME",
        help="Override config model_profile (must exist under model_profiles in YAML)",
    )
    parser.add_argument(
        "--c-dir",
        type=Path,
        default=None,
        help="Directory of .c snippet files (default: paths.c_sources_dir from config)",
    )
    parser.add_argument(
        "--function",
        dest="function_name",
        default=None,
        metavar="NAME",
        help="C/L function name for all inputs (default: each file's stem, e.g. abs_int.c → abs_int)",
    )
    parser.add_argument(
        "--recursive-c",
        action="store_true",
        help="Include .c files under subdirectories of the C source directory",
    )
    args = parser.parse_args()

    config = load_config(args.config, model_profile=args.model_profile)
    run_dir = _new_run_dir(config.paths.results_dir)
    log_path = run_dir / "llm_calls.jsonl"

    client = ModelClient(
        log_path,
        model=config.model,
        llm_timeout=config.timeouts.llm_seconds,
    )
    pm = config.prove_model
    prove_extra = (
        {"reasoning_effort": pm.reasoning_effort} if pm.reasoning_effort else None
    )
    prove_client = ModelClient(
        log_path,
        model=ModelConfig(
            base_url=pm.base_url,
            model_name=pm.model_name,
            api_key=pm.api_key,
        ),
        llm_timeout=pm.llm_seconds,
        extra_chat_body=prove_extra,
    )
    gtm = config.generate_tests_model
    tests_client = ModelClient(
        log_path,
        model=ModelConfig(
            base_url=gtm.base_url,
            model_name=gtm.model_name,
            api_key=gtm.api_key,
        ),
        llm_timeout=gtm.llm_seconds,
    )

    c_root = (args.c_dir or config.paths.c_sources_dir).resolve()
    c_files = _discover_c_files(c_root, recursive=args.recursive_c)

    print(f"[pipeline] Run directory: {run_dir}")
    print(f"[pipeline] C sources: {c_root} ({len(c_files)} file(s))")

    if not c_files:
        print("[pipeline] No .c files found; check --c-dir / paths.c_sources_dir.", file=sys.stderr)
        return 1

    failed_cases: list[str] = []
    for c_file in c_files:
        fn = args.function_name if args.function_name is not None else c_file.stem
        cid = _case_id(c_root, c_file)
        rc = run_single_c_case(
            config=config,
            client=client,
            tests_client=tests_client,
            prove_client=prove_client,
            run_dir=run_dir,
            c_root=c_root,
            c_file=c_file,
            function_name=fn,
        )
        if rc != 0:
            failed_cases.append(cid)
            print(f"[pipeline] Case {cid!r} failed; continuing with remaining .c files …")

    print(f"[pipeline] Artifacts: {run_dir}")
    if failed_cases:
        print(
            f"[pipeline] Finished with {len(failed_cases)} failed case(s): {', '.join(failed_cases)}",
            file=sys.stderr,
        )
        return 1
    print("[pipeline] Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

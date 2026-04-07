"""OpenAI function-calling tool: lean_check.

Exposes ``lake env lean`` as a tool the model can call mid-generation to get
immediate compiler feedback on a Lean 4 snippet, enabling iterative in-session
repair without external orchestrator round-trips.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from pipeline.config import AppConfig
from pipeline.translate_validate import check_defs_compile

# OpenAI-compatible tool schema.
LEAN_CHECK_SCHEMA: dict = {
    "type": "function",
    "function": {
        "name": "lean_check",
        "description": (
            "Compile a Lean 4 code snippet. `import Mathlib` is prepended automatically. "
            "Returns the string 'OK' on success, or the full compiler error output on failure. "
            "Call this before emitting your final ```lean fence to confirm the code compiles."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "Lean 4 code to compile (one or more top-level definitions or declarations).",
                }
            },
            "required": ["code"],
        },
    },
}


def make_lean_check_handler(
    config: AppConfig,
    scratch_path: Path,
) -> Callable[[str], str]:
    """Return a tool handler ``(args_json) -> result_str`` for the lean_check tool.

    The handler writes to ``scratch_path``, invokes ``lake env lean``, and returns
    ``'OK'`` or the compiler error string.  Re-uses the same scratch file across
    calls (it is overwritten each time).
    """

    def handler(args_json: str) -> str:
        try:
            args = json.loads(args_json)
        except json.JSONDecodeError as exc:
            return f"lean_check: could not parse arguments JSON: {exc}"
        code = args.get("code", "")
        if not code.strip():
            return "lean_check: 'code' argument is empty."
        err = check_defs_compile(
            config=config,
            lean_defs=code,
            scratch_lean_path=scratch_path,
        )
        return "OK" if err is None else err

    return handler

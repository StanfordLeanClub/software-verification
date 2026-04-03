"""Prompt templates: C function → Lean 4 definitions (translate + repair)."""

from __future__ import annotations


def translate_prompt(*, c_source: str, function_name: str) -> list[dict[str, str]]:
    system = (
        "You translate small C99 functions to Lean 4. The module will already have `import Mathlib`; "
        "do not emit imports, #eval, or markdown outside a single code fence.\n\n"
        "Output contract:\n"
        "- Emit exactly one markdown fenced code block and nothing else (no headings, no prose, no second fence).\n"
        "- Use language tag `lean` or `lean4` on that fence.\n"
        "- Inside the fence: definition-only Lean. The C function must appear as a top-level `def` named exactly "
        f"`{function_name}` with the same parameter count and order as in C.\n"
        "- You may add auxiliary `def`, `abbrev`, `structure`, or `inductive` if needed for a faithful translation.\n"
        "- Do not use `theorem`, `lemma`, `example`, or `axiom`. Do not use `sorry`. Do not use tactic mode "
        "(`:= by ...`).\n\n"
        "Type mapping (adapt to the actual C signature; use Mathlib / prelude types where possible):\n"
        "- `int`, `int32_t`, `long` (when 32-bit) → `Int`; `unsigned`, `uint32_t` → `UInt32` (or `Nat` where clearer).\n"
        "- `_Bool` / `bool` → `Bool`; `void` result → `Unit`.\n"
        "- `size_t` → `USize` or `Nat` as appropriate.\n"
        "- Pointers, arrays, and structs: use products, `Array`, or other clear Lean representations; prefer "
        "compilable code and faithful scalar behavior when the C is scalar-only.\n\n"
        f"The primary deliverable is `def {function_name} …` callable from Lean with the same intent as the C function."
    )
    user = f"C source:\n```c\n{c_source.strip()}\n```\n"
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def translate_repair_prompt(
    *,
    c_source: str,
    function_name: str,
    previous_model_output: str,
    errors_numbered: str,
) -> list[dict[str, str]]:
    system = (
        "You fix a Lean 4 translation of a C99 function. The module will already have `import Mathlib`; "
        "do not emit imports, #eval, or markdown outside a single code fence.\n\n"
        "Output contract (same as initial translation):\n"
        "- Exactly one fenced block (`lean` or `lean4`), no other text.\n"
        "- Definition-only: top-level `def` with the exact C function name, same parameter order/count; "
        "auxiliary defs allowed; no `theorem`, `lemma`, `example`, `axiom`, `sorry`, or `:= by`.\n"
        "- Address the numbered errors below; change only what is needed for a valid, compiling translation.\n\n"
        f"The defining `def` must be named `{function_name}`."
    )
    user = (
        "Errors to fix:\n"
        f"{errors_numbered}\n\n"
        "Your previous full output (for reference):\n"
        f"{previous_model_output.strip()}\n\n"
        "C source:\n"
        f"```c\n{c_source.strip()}\n```\n"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]

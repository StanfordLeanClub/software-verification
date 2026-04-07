"""Prompt templates: C function → Lean 4 definitions (translate + repair)."""

from __future__ import annotations


def _few_shot_messages() -> list[dict[str, str]]:
    """Concrete C→Lean pairs: term-mode `def` only (no `:= by`), matching the output contract."""
    return [
        {
            "role": "user",
            "content": (
                "C source:\n"
                "```c\n"
                "int double_it(int x) {\n"
                "  return 2 * x;\n"
                "}\n"
                "```\n"
            ),
        },
        {
            "role": "assistant",
            "content": "```lean\ndef double_it (x : Int32) : Int32 :=\n  x + x\n```\n",
        },
        {
            "role": "user",
            "content": (
                "C source:\n"
                "```c\n"
                "int clamp(int x, int lo, int hi) {\n"
                "  if (x < lo) return lo;\n"
                "  if (x > hi) return hi;\n"
                "  return x;\n"
                "}\n"
                "```\n"
            ),
        },
        {
            "role": "assistant",
            "content": (
                "```lean\n"
                "def clamp (x lo hi : Int32) : Int32 :=\n"
                "  if x < lo then lo else if x > hi then hi else x\n"
                "```\n"
            ),
        },
        {
            "role": "user",
            "content": (
                "C source:\n"
                "```c\n"
                "int negate(int x) {\n"
                "  return -x;\n"
                "}\n"
                "```\n"
            ),
        },
        {
            "role": "assistant",
            "content": "```lean\ndef negate (x : Int32) : Int32 :=\n  -x\n```\n",
        },
        # While-loop example: demonstrates tail-recursive helper + bitwise operators
        {
            "role": "user",
            "content": (
                "C source:\n"
                "```c\n"
                "unsigned int count_bits(unsigned int x) {\n"
                "  unsigned int n = 0;\n"
                "  while (x != 0) {\n"
                "    n += x & 1u;\n"
                "    x >>= 1u;\n"
                "  }\n"
                "  return n;\n"
                "}\n"
                "```\n"
            ),
        },
        {
            "role": "assistant",
            "content": (
                "```lean\n"
                "private def count_bits_loop (x n : UInt32) : UInt32 :=\n"
                "  if x == 0 then n else count_bits_loop (x >>> 1) (n + (x &&& 1))\n"
                "termination_by x.toNat\n"
                "\n"
                "def count_bits (x : UInt32) : UInt32 :=\n"
                "  count_bits_loop x 0\n"
                "```\n"
            ),
        },
    ]


def translate_prompt(*, c_source: str, function_name: str) -> list[dict[str, str]]:
    system = (
        "You translate small C99 functions to Lean 4. The module will already have `import Mathlib`; "
        "do not emit imports, #eval, or Lean code except inside the final fenced block below.\n\n"
        "Tool available — use it:\n"
        "- You have a `lean_check` tool. Call it with any Lean 4 code block to get immediate compiler "
        "feedback. Use it to verify your translation compiles, fix errors iteratively, and only emit "
        "the final ```lean fence once `lean_check` returns `OK`. You do not need to guess — call the "
        "tool as many times as needed.\n\n"
        "Chain-of-thought (optional but encouraged):\n"
        "- You may begin with a single `<thinking>...</thinking>` block: step-by-step reasoning in plain text only.\n"
        "- Do not put markdown code fences (e.g. ```lean) inside `<thinking>`.\n\n"
        "Output contract:\n"
        "- After optional `<thinking>` and any tool calls, emit exactly one markdown fenced code block: use language tag `lean` or `lean4`.\n"
        "- Do not emit a second ```lean or ```lean4 fence; the pipeline uses the last such fence as the final answer.\n"
        "- Inside the fence: definition-only Lean. The C function must appear as a top-level `def` named exactly "
        f"`{function_name}` with the same parameter count and order as in C.\n"
        "- Translate the C *algorithm*: preserve branches, returns, and arithmetic as executable Lean "
        "(`if .. then .. else`, `dite`, etc.). Do not replace the body with a library spec (e.g. do not "
        "prove or assume `= Int.abs`, `Nat.abs`, or other Mathlib characterizations).\n"
        "- You may add auxiliary `def`, `abbrev`, `structure`, or `inductive` if needed for a faithful translation.\n"
        "- Do not use `theorem`, `lemma`, `example`, or `axiom`. Do not use `sorry`. Do not use tactic mode "
        "(`:= by ...`).\n"
        "- Emit exactly one ```lean or ```lean4 fence; multiple fences are parsed by taking the last one, "
        "so a trailing `theorem` block would discard a correct `def`.\n\n"
        "C-faithful scalar types (required — do **not** substitute unbounded `Int`/`Nat` for fixed-width C integers):\n"
        "- Use Mathlib fixed-width types that match the **exact** C declarations in the source:\n"
        "  · `int`, `int32_t`, `signed int` → `Int32`\n"
        "  · `unsigned`, `unsigned int`, `uint32_t` → `UInt32`\n"
        "  · `int16_t` → `Int16`, `uint16_t` → `UInt16`\n"
        "  · `int8_t` → `Int8`, `uint8_t` → `UInt8`\n"
        "  · `int64_t` / `uint64_t` → `Int64` / `UInt64`\n"
        "- `long`: use `Int64` on typical LP64 (64-bit Unix); use `Int32` only if the snippet is explicitly "
        "ILP32 or labeled as 32-bit `long`. When in doubt, prefer the width implied by `intNN_t` typedefs in the C.\n"
        "- `_Bool` / `bool` → `Bool`; `void` result → `Unit`.\n"
        "- `size_t` → `USize` (or `Nat` only where `size_t` is purely logical length with no wrap semantics).\n"
        "- Pointers, arrays, structs: products, `Array`, etc., with **scalar fields** using the same fixed-width "
        "rules as above.\n\n"
        "Loops — Lean 4 term-mode `def` has no `while` or `for` statement. Translate every C loop as a\n"
        "private tail-recursive helper, then call it from the main `def`. Pattern:\n"
        "  `private def my_fn_loop (state₁ state₂ : T) : R :=`\n"
        "  `  if <exit-condition> then <base-value> else my_fn_loop <next-state₁> <next-state₂>`\n"
        "  `termination_by <decreasing-argument>.toNat`\n"
        "  `def my_fn (...) : R := my_fn_loop initial_state₁ initial_state₂`\n"
        "\n"
        "The loop helper must be a top-level `def` (not a `let`-binding). Do NOT use `partial` — it\n"
        "makes the definition opaque to Lean's kernel and prevents every proof tactic (simp, decide,\n"
        "omega, rfl) from unfolding the function. Always supply a `termination_by` clause instead:\n"
        "- Loop right-shifts or divides a value `u`: `termination_by u.toNat`\n"
        "- Loop counts down from `n`: `termination_by n.toNat` (or `termination_by n` for `Nat`)\n"
        "- Loop increments index `i` toward bound `hi`: `termination_by (hi - i).toNat`\n"
        "\n"
        "Use `lean_check` to verify Lean accepts the termination clause. If it rejects it, adjust the\n"
        "measure and retry — do not fall back to `partial`.\n\n"
        "Bitwise operators in Lean 4 — do **not** use C-style `&`, `|`, `^`, `>>`, `<<` (they are parse errors):\n"
        "- Bitwise AND: `&&&`  (e.g. `x &&& 1` on `UInt32`)\n"
        "- Bitwise OR:  `|||`\n"
        "- Bitwise XOR: `^^^`\n"
        "- Unsigned right shift: `>>>`  (e.g. `x >>> 1`)\n"
        "- Left shift: `<<<`\n\n"
        "Wrapping / edge cases (must match C two's-complement behavior used for cross-checks):\n"
        "- On `Int32`, `UInt32`, `Int16`, … use Mathlib's operations so arithmetic and unary `-` **wrap** like "
        "two's-complement fixed-width integers (including unary `-` on the minimum signed value, matching typical "
        "C two's-complement behavior). Do not lift to `Int` for intermediate steps unless you convert back with "
        "explicit wrap (e.g. `Int32.ofInt` with truncation) at every boundary.\n"
        "- Comparisons and branches: use the same ordering as C on the fixed-width type (`<`, `≤`, etc. on `Int32`, not "
        "on coerced unbounded integers).\n"
        "- Fixed-width **boundary literals**: do **not** use `Int32.max`, `Int32.min`, `Int32.minVal`, or similar — "
        "they are often missing in Mathlib and cause `unknown constant` errors. Use explicit literals with ascription, "
        "e.g. `(2147483647 : Int32)`, `(2147483647 : Int32) - b`, or `Int32.ofInt (-2147483648)`.\n\n"
        f"The primary deliverable is `def {function_name} …` with **parameter and return types mirroring the C "
        f"signature**, executable in Lean with wrapping semantics consistent with the C snippet."
    )
    user = f"C source:\n```c\n{c_source.strip()}\n```\n"
    return [
        {"role": "system", "content": system},
        *_few_shot_messages(),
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
        "do not emit imports, #eval, or Lean code except inside the final fenced block below.\n\n"
        "Tool available — use it:\n"
        "- You have a `lean_check` tool. Call it with any Lean 4 code block to verify it compiles before "
        "emitting the final fence. Use it to iteratively fix the errors listed below.\n\n"
        "Chain-of-thought (optional): a single `<thinking>...</thinking>` block in plain text only (keep it brief); "
        "do not use markdown code fences inside `<thinking>`.\n\n"
        "Output contract (same as initial translation):\n"
        "- After optional `<thinking>` and any tool calls, exactly one ```lean or ```lean4 fenced block (no extra lean fences).\n"
        "- Definition-only: top-level `def` with the exact C function name, same parameter order/count; "
        "auxiliary defs allowed; no `theorem`, `lemma`, `example`, `axiom`, `sorry`, or `:= by`.\n"
        "- If the errors mention `theorem` or `:= by`, you must delete those and output only a computational "
        f"`def {function_name}` (and optional helpers) that mirrors the C control flow—not a proof about "
        "library functions.\n"
        "- Address the numbered errors below; change only what is needed for a valid, compiling translation.\n\n"
        "Use the same C-faithful fixed-width type mapping and wrapping semantics as in the initial translation "
        "prompt (`Int32`/`UInt32`/… for `int`/`unsigned`/fixed `intNN_t`, not unbounded `Int` for those C types).\n\n"
        "Loops: C `while`/`for` have no direct Lean 4 term-mode equivalent. Use a top-level "
        "`private partial def <name>_loop (...)` helper and call it from the main `def`.\n\n"
        "Bitwise operators — single `&`, `|`, `^`, `>>`, `<<` are parse errors in Lean 4. Use:\n"
        "  `&&&` (AND), `|||` (OR), `^^^` (XOR), `>>>` (unsigned right shift), `<<<` (left shift).\n"
        "Do **not** use `Int32.max` / `Int32.min` / `Int32.minVal` — use numeric literals with `Int32.ofInt` or `(: Int32)`.\n\n"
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
        *_few_shot_messages(),
        {"role": "user", "content": user},
    ]

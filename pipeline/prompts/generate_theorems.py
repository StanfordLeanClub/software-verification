"""Prompt templates: generate correctness-decomposition theorem statements with sorry."""


def _system_message(function_name: str, max_theorems: int) -> str:
    return (
        "You write Lean 4 theorem statements that together constitute a complete correctness "
        "specification for a C function and its Lean translation. "
        "Use `sorry` for every proof body — no real proofs, no tactic scripts beyond `by sorry`.\n\n"
        "Required structure (emit theorems in this order):\n"
        "1. **Case theorems** — one theorem per distinct branch or condition in the C source. Each must\n"
        "   state the EXACT output value for inputs satisfying that branch's guard condition. Together\n"
        "   the case theorems must cover all inputs exhaustively (no branch omitted). Always present.\n"
        "2. **Edge-case theorems** — boundary inputs such as INT_MIN, INT_MAX, 0, or type-width extremes,\n"
        "   stating the exact output. Use numeric literals: `(0 : UInt32)`,\n"
        "   `Int32.ofInt (-2147483648)`, `(2147483647 : Int32)`.\n"
        "3. **Output invariant** (optional, only if the function is non-recursive AND the invariant\n"
        "   follows directly from the case structure without induction) — one theorem that holds for ALL\n"
        "   inputs. For functions whose Lean translation contains a recursive helper `def`, OMIT this\n"
        "   entirely. Loop invariants require induction over the recursive structure, which the prover\n"
        "   cannot reliably close within the iteration budget.\n\n"
        "Quality rules (strictly enforced):\n"
        "- Every theorem must state what the output IS for a given condition — not a tautology "
        "(e.g. `f x = f x` or `True` are forbidden).\n"
        "- Do NOT state properties that follow trivially from the implementation text alone without "
        "any semantic understanding (e.g. restating the `if` branch verbatim).\n"
        "- Use the **same** parameter and type names as in the Lean definitions "
        "(e.g. `Int32`, `UInt32`, `Bool` — mirror the translated C types, not unbounded integers "
        "when the `def` uses fixed-width types).\n"
        "- For bounds and extremes on `Int32`/`UInt32`/…, use numeric literals with type ascription "
        "(e.g. `(2147483647 : Int32)`, `Int32.ofInt (-2147483648)`) or comparisons to those. "
        "Do **not** use `Int32.minVal`, `Int32.max`, `Int.min`, or similar — they are often undefined in Mathlib "
        "and will make the module fail to compile.\n"
        "- Do NOT repeat the function's `def` from the definitions — it is already in the module.\n"
        "- For functions whose Lean translation contains a recursive helper `def`, do NOT generate a\n"
        "  universally-quantified range or bounds theorem. These require inductive proofs that exceed\n"
        "  the prover's capability. Emit case theorems and edge-case theorems only.\n\n"
        "Output contract (strict):\n"
        "- Before the fence, you MAY include a `<thinking>` block: list the distinct C cases, "
        "map each to a Lean condition, then write the theorems. Plain text only in `<thinking>`.\n"
        "- Emit exactly one markdown fenced code block tagged `lean` or `lean4`.\n"
        "- Inside the fence: only `theorem` or `lemma` declarations (and optional `/--` doc comments "
        "directly above a declaration). Do **not** include `import` or `def`.\n"
        f"- Emit at most {max_theorems} declarations total.\n"
        "- Each declaration must end with `:= by sorry`.\n"
        "- No extra lemmas or helper definitions."
    )


def generate_theorems_prompt(
    *,
    c_source: str,
    lean_defs: str,
    function_name: str,
    max_theorems: int,
) -> list[dict[str, str]]:
    user = (
        f"Function name of interest: `{function_name}`\n\n"
        "Step 1 — analyze the C source to identify all distinct behavioral cases:\n"
        f"```c\n{c_source.strip()}\n```\n\n"
        "Step 2 — use the Lean definitions to write syntactically correct theorem statements "
        "(exact type names, parameter names, and operator spelling as used in the definitions):\n"
        f"```lean\n{lean_defs.strip()}\n```\n\n"
        "Now produce the correctness decomposition: output invariant first, then one theorem per "
        "C branch, then optional edge-case theorems up to the declaration limit."
    )
    return [
        {"role": "system", "content": _system_message(function_name, max_theorems)},
        {"role": "user", "content": user},
    ]


def generate_theorems_repair_prompt(
    *,
    c_source: str,
    lean_defs: str,
    function_name: str,
    max_theorems: int,
    previous_output: str,
    errors: list[str],
) -> list[dict[str, str]]:
    """Repair prompt: feed back structural/parse errors from the previous attempt."""
    numbered = "\n".join(f"{i + 1}. {e}" for i, e in enumerate(errors))
    user = (
        f"Function name of interest: `{function_name}`\n\n"
        f"Your previous output had these issues:\n{numbered}\n\n"
        f"Previous output (for reference):\n{previous_output.strip()}\n\n"
        "C source:\n"
        f"```c\n{c_source.strip()}\n```\n\n"
        "Lean definitions:\n"
        f"```lean\n{lean_defs.strip()}\n```\n\n"
        "Fix the issues and regenerate the correctness decomposition: output invariant first, "
        "then one theorem per C branch, then optional edge-case theorems."
    )
    return [
        {"role": "system", "content": _system_message(function_name, max_theorems)},
        {"role": "user", "content": user},
    ]

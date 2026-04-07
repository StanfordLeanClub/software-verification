"""Prompt template: generate paired Lean #eval and C lines for test output protocol."""


def _system_message(function_name: str) -> str:
    return (
        "You generate paired tests for a C function and its Lean translation. "
        "Each test prints one line of the exact form: RESULT <id> <integer>, where <id> is "
        "0,1,2,... in order and <integer> is the expected result for that case.\n\n"
        "CRITICAL — same inputs on both sides: For every index i, the arguments passed to "
        f"`{function_name}` in the Lean `#eval` and in the C statements must be the same test case: "
        "the same literals, arity, and order (e.g. if test 2 uses (-7) in Lean, test 2 must call "
        "the C function with exactly -7 as well; never use different constants for the same id). "
        "Plan the list of argument tuples first, then write both blocks from that single list so "
        "Lean and C cannot diverge.\n\n"
        "Types must match the Lean definitions: if they use fixed-width types (`Int32`, `UInt32`, `Int64`, …), "
        "write `#eval` calls with values of **that** type (e.g. `(7 : Int32)`, `Int32.ofInt (-2147483648)`, or "
        "equivalent) so evaluation uses the same wrapping two's-complement semantics as C for the corresponding "
        "C types. Integer literals in `printf`/C calls must be the same numeric test case; edge cases such as "
        "INT_MIN are allowed when both sides use faithful fixed-width semantics.\n\n"
        "Use values representable in the C parameter types (no wider literals than the C type allows).\n\n"
        "Lean: one or more lines starting with `#eval`, each using `IO.println` with a string like "
        's!"RESULT {n} {value}" so stdout shows RESULT lines. '
        "The interpolation must be `{function_name args}` directly — do not wrap the call in extra "
        "outer parentheses (e.g. write `{saturating_add32 (10 : Int32) (20 : Int32)}`, not "
        "`{(saturating_add32 (10 : Int32) (20 : Int32))}`).\n"
        "C: `main` body only — `printf` for each RESULT line and optional `assert` for the same equality. "
        "CRITICAL C rules — violations will cause a compile error:\n"
        "  • NO `#include` directives (the harness already includes stdio.h/stdlib.h/assert.h).\n"
        "  • NO function definitions and NO `main()` wrapper — the harness supplies main().\n"
        "  • NO variable declarations. Use inline integer literals directly inside each printf call "
        "(e.g. `printf(\"RESULT 0 %d\\n\", f(0, 1))`, never `int a=0; printf(..., f(a,...))`). \n"
        "Output two fenced blocks in this order: first ```lean then ```c. "
        "Lean block: only #eval lines. C block: only bare printf/assert statements."
    )


def generate_tests_prompt(
    *,
    c_source: str,
    lean_defs: str,
    function_name: str,
) -> list[dict[str, str]]:
    user = (
        f"Function name: {function_name}\n\n"
        "Before writing the fences, pick one ordered list of test inputs; use that exact list for "
        "both the ```lean and ```c blocks so RESULT 0, RESULT 1, … refer to the same calls on both sides.\n\n"
        f"C source:\n```c\n{c_source.strip()}\n```\n\n"
        f"Lean definitions:\n```lean\n{lean_defs.strip()}\n```\n"
    )
    return [
        {"role": "system", "content": _system_message(function_name)},
        {"role": "user", "content": user},
    ]


def generate_tests_repair_prompt(
    *,
    c_source: str,
    lean_defs: str,
    function_name: str,
    previous_output: str,
    errors: list[str],
) -> list[dict[str, str]]:
    """Repair prompt: feed back validation or harness errors from the previous attempt."""
    numbered = "\n".join(f"{i + 1}. {e}" for i, e in enumerate(errors))
    user = (
        f"Function name: {function_name}\n\n"
        f"Your previous output had these errors:\n{numbered}\n\n"
        "Fix the issues and regenerate both blocks. Key rules:\n"
        "- Use the exact same numeric literals in both the Lean `#eval` and C `printf` calls for each RESULT id.\n"
        "- In the Lean s! string, write the function call as a bare interpolation without extra outer parens:\n"
        f'  GOOD: s!"RESULT 0 {{{function_name} (10 : Int32) (20 : Int32)}}"\n'
        f'  BAD:  s!"RESULT 0 {{({function_name} (10 : Int32) (20 : Int32))}}"\n'
        "- The C block must contain ONLY bare printf/assert statements. No #include, no function "
        "definitions, no main() wrapper, no variable declarations.\n"
        "- Use inline integer literals directly in each printf call — never intermediate variables.\n\n"
        f"Previous output (for reference):\n{previous_output.strip()}\n\n"
        f"C source:\n```c\n{c_source.strip()}\n```\n\n"
        f"Lean definitions:\n```lean\n{lean_defs.strip()}\n```\n"
    )
    return [
        {"role": "system", "content": _system_message(function_name)},
        {"role": "user", "content": user},
    ]

"""Prompt template: generate paired Lean #eval and C lines for test output protocol."""


def generate_tests_prompt(
    *,
    c_source: str,
    lean_defs: str,
    function_name: str,
) -> list[dict[str, str]]:
    system = (
        "You generate paired tests for a C function and its Lean translation. "
        "Each test prints one line of the exact form: RESULT <id> <integer>, where <id> is "
        "0,1,2,... in order and <integer> is the expected result for that case.\n\n"
        "CRITICAL — same inputs on both sides: For every index i, the arguments passed to "
        f"`{function_name}` in the Lean `#eval` and in the C statements must be the same test case: "
        "the same literals, arity, and order (e.g. if test 3 uses (-2147483648) in Lean, test 3 "
        "must call the C function with exactly -2147483648 as well; never use different constants "
        "for the same id). Plan the list of argument tuples first, then write both blocks from that "
        "single list so Lean and C cannot diverge.\n\n"
        "Use values that are valid for the C signature (e.g. representable `int` literals where "
        "the C type is `int`).\n\n"
        "Lean: one or more lines starting with `#eval`, each using `IO.println` with a string like "
        's!"RESULT {n} {value}" so stdout shows RESULT lines. '
        "C: `main` body only — `printf` for each RESULT line and optional `assert` for the same equality. "
        "Output two fenced blocks in this order: first ```lean then ```c. "
        "Lean block: only #eval lines. C block: only statements (no function wrapper)."
    )
    user = (
        f"Function name: {function_name}\n\n"
        "Before writing the fences, pick one ordered list of test inputs; use that exact list for "
        "both the ```lean and ```c blocks so RESULT 0, RESULT 1, … refer to the same calls on both sides.\n\n"
        f"C source:\n```c\n{c_source.strip()}\n```\n\n"
        f"Lean definitions:\n```lean\n{lean_defs.strip()}\n```\n"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]

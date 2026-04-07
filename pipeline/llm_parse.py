"""Extract fenced code blocks from LLM markdown responses."""

from __future__ import annotations

import re

# Must match the marker emitted by ``build_lean_module`` in ``pipeline.main``.
GENERATED_THEOREMS_MARKER = "/-! Generated theorems -/"

_LEAN_FENCE = re.compile(
    r"```(?:lean4|lean)\s*(?:\n)?(.*?)```",
    re.DOTALL | re.IGNORECASE,
)
_THEOREM_DECL = re.compile(r"(?m)^\s*(theorem|lemma)\s+")


def fenced_blocks(text: str, lang: str) -> list[str]:
    tag = re.escape(lang)
    pattern = rf"```{tag}\s*(?:\n)?(.*?)```"
    return [m.strip() for m in re.findall(pattern, text, flags=re.DOTALL | re.IGNORECASE)]


def first_fence(text: str, lang: str) -> str | None:
    blocks = fenced_blocks(text, lang)
    return blocks[0] if blocks else None


def lean_fences_in_order(text: str) -> list[str]:
    """All ```lean / ```lean4 blocks in source order (non-empty bodies only)."""
    return [m.group(1).strip() for m in _LEAN_FENCE.finditer(text) if m.group(1).strip()]


def last_lean_codeblock(text: str) -> str | None:
    """Last ```lean / ```lean4 body in document order, or None. Prefer after CoT when multiple fences exist."""
    fences = lean_fences_in_order(text)
    return fences[-1] if fences else None


_THINKING_SPAN = re.compile(r"<thinking>.*?</thinking>", re.DOTALL | re.IGNORECASE)


def strip_thinking_spans(text: str) -> str:
    """Remove `<thinking>...</thinking>` regions (case-insensitive); used before parsing Lean from model output."""
    return _THINKING_SPAN.sub("", text).strip()


def extract_theorem_block(lean: str) -> str | None:
    """Slice from the first top-level ``theorem`` / ``lemma`` to end of string."""
    m = _THEOREM_DECL.search(lean)
    if not m:
        return None
    return lean[m.start() :].strip()


def strip_leading_duplicate_function_def(lean: str, function_name: str) -> str:
    """Drop a redundant top-level ``def function_name`` (and optional preceding ``/-- ... -/``).

    ``generate_theorems`` must only emit ``theorem``/``lemma``; the real definition already lives in
    ``lean_defs``. Repeating ``def function_name`` makes Lean fail with 'already been declared'.
    """

    def strip_once(text: str) -> str:
        lines = text.splitlines()
        i = 0
        n = len(lines)

        def is_blank(idx: int) -> bool:
            return idx >= n or not lines[idx].strip()

        while i < n and is_blank(i):
            i += 1
        if i < n and lines[i].lstrip().startswith("/--"):
            j = i
            while j < n and "-/" not in lines[j]:
                j += 1
            if j < n:
                j += 1
                i = j
            while i < n and is_blank(i):
                i += 1

        def_pat = re.compile(
            rf"^(?:private\s+|protected\s+|noncomputable\s+)*def\s+{re.escape(function_name)}\b"
        )
        if i >= n:
            return text.strip()
        if not def_pat.match(lines[i].strip()):
            return text.strip()

        i += 1
        while i < n:
            if is_blank(i):
                i += 1
                continue
            stripped = lines[i].lstrip()
            if (
                stripped.startswith("theorem ")
                or stripped.startswith("lemma ")
                or stripped.startswith("/--")
            ):
                break
            if lines[i] and not lines[i][0].isspace():
                break
            i += 1
        while i < n and is_blank(i):
            i += 1
        return "\n".join(lines[i:]).strip()

    text = lean.strip()
    for _ in range(8):
        nxt = strip_once(text)
        if nxt == text:
            return nxt
        text = nxt
    return text


def _theorem_section(module: str) -> str:
    """Text after ``GENERATED_THEOREMS_MARKER``, or the whole module if the marker is absent."""
    idx = module.find(GENERATED_THEOREMS_MARKER)
    if idx < 0:
        return module.strip()
    return module[idx + len(GENERATED_THEOREMS_MARKER) :].lstrip()


_DECL_NAME_ON_LINE = re.compile(r"^(theorem|lemma)\s+([a-zA-Z_][\w']*)")


def _first_decl_name(decl_text: str) -> str | None:
    """Top-level declaration name from the first substantive line (skips blank and comments)."""
    for line in decl_text.splitlines():
        s = line.strip()
        if not s or s.startswith("--") or s.startswith("/-"):
            continue
        m = _DECL_NAME_ON_LINE.match(s)
        if m:
            return m.group(2)
    return None


def _split_top_level_theorems(section: str) -> list[tuple[str, str]]:
    """Ordered (name, full_declaration) for each top-level ``theorem`` / ``lemma`` in ``section``."""
    text = section.strip()
    if not text:
        return []
    matches = list(_THEOREM_DECL.finditer(text))
    if not matches:
        return []
    out: list[tuple[str, str]] = []
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        decl = text[start:end].strip()
        name = _first_decl_name(decl)
        if name:
            out.append((name, decl))
    return out


_STUB_SORRY = re.compile(r":=\s*by\s+sorry\b", re.DOTALL)


def theorem_proof_stats(module: str) -> tuple[int, int]:
    """Count top-level ``theorem``/``lemma`` declarations after the generated-theorems marker.

    Returns ``(total, without_stub)`` where ``without_stub`` is the number of declarations
    whose proof is not ``by sorry`` (other ``sorry`` inside a tactic script is not detected).
    """
    section = _theorem_section(module)
    decls = _split_top_level_theorems(section)
    if not decls:
        return (0, 0)
    total = len(decls)
    without_stub = sum(1 for _, decl in decls if not _STUB_SORRY.search(decl))
    return (total, without_stub)


def _theorem_slice_from_fence(fence: str) -> str:
    """Post-marker theorem region of a full module, else theorem-only tail of ``fence``."""
    f = fence.strip()
    if not f:
        return ""
    idx = f.find(GENERATED_THEOREMS_MARKER)
    if idx >= 0:
        return f[idx + len(GENERATED_THEOREMS_MARKER) :].lstrip()
    block = extract_theorem_block(f)
    return block if block else ""


def _last_decl_for_name(section: str, name: str) -> str | None:
    """Last top-level ``theorem``/``lemma`` named ``name`` in ``section``."""
    decls = _split_top_level_theorems(section)
    hits = [d for n, d in decls if n == name]
    return hits[-1] if hits else None


def merge_prove_lean_response(prior_module: str, raw_llm_text: str) -> str:
    """Merge model output into the prior module without changing the prefix through the theorems marker.

    For each existing ``theorem``/``lemma`` after the marker (in order), use the declaration from
    the **last** ```lean fence that contains that name; if the last fence omits it, search earlier
    fences. Names not found anywhere keep the prior text. Extra top-level lemmas in the model
    output are ignored (proofs should be self-contained).
    """
    prior = prior_module.strip()
    marker_idx = prior.find(GENERATED_THEOREMS_MARKER)
    if marker_idx < 0:
        return prior
    prefix = prior[: marker_idx + len(GENERATED_THEOREMS_MARKER)].rstrip() + "\n"
    prior_section = _theorem_section(prior)
    prior_list = _split_top_level_theorems(prior_section)
    if not prior_list:
        return prior
    fences = lean_fences_in_order(raw_llm_text)
    if not fences:
        return prior

    merged_decls: list[str] = []
    for decl_name, old_decl in prior_list:
        chosen = old_decl
        for fence in reversed(fences):
            slice_ = _theorem_slice_from_fence(fence)
            hit = _last_decl_for_name(slice_, decl_name)
            if hit is not None:
                chosen = hit
                break
        merged_decls.append(chosen)

    body = "\n\n".join(merged_decls) + "\n"
    return prefix + body


def first_lean_codeblock(text: str) -> str | None:
    """First ```lean4 or ```lean block. Tries ``lean4`` first so ``lean`` does not prefix-match ``lean4``."""
    for tag in ("lean4", "lean"):
        block = first_fence(text, tag)
        if block and block.strip():
            return block.strip()
    return None


def truncate_lean_theorems(lean: str, max_theorems: int) -> str:
    """Keep only the first ``max_theorems`` top-level ``theorem`` / ``lemma`` declarations.

    Splits on lines that start (after whitespace) with ``theorem`` or ``lemma``. Multiline
    bodies are kept as long as inner lines do not look like a new declaration at column 0.
    """
    text = lean.strip()
    if max_theorems < 1 or not text:
        return text
    pat = re.compile(r"(?m)^\s*(theorem|lemma)\s+")
    matches = list(pat.finditer(text))
    if len(matches) <= max_theorems:
        return text
    return text[: matches[max_theorems].start()].rstrip()


def lean_fence_then_c_fence(text: str) -> tuple[str | None, str | None]:
    """First ```lean block, then first ```c block after that fence (ordered parse)."""
    lean_m = re.search(r"```lean\s*(?:\n)?(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    if not lean_m:
        return None, None
    lean_body = lean_m.group(1).strip()
    after = text[lean_m.end() :]
    c_m = re.search(r"```c\s*(?:\n)?(.*?)```", after, flags=re.DOTALL | re.IGNORECASE)
    if not c_m:
        return lean_body, None
    return lean_body, c_m.group(1).strip()

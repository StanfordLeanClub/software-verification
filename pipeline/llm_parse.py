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


def looks_like_full_lean_module(text: str) -> bool:
    """True if the model likely returned a whole file (imports + structure), not just theorems."""
    s = text.strip()
    if not re.search(r"(?m)^\s*import\s+", s):
        return False
    has_marker = GENERATED_THEOREMS_MARKER in s
    has_eval = "#eval" in s
    has_def = bool(re.search(r"(?m)^\s*def\s+", s))
    return has_marker or (has_eval and has_def)


def extract_theorem_block(lean: str) -> str | None:
    """Slice from the first top-level ``theorem`` / ``lemma`` to end of string."""
    m = _THEOREM_DECL.search(lean)
    if not m:
        return None
    return lean[m.start() :].strip()


def _theorem_section(module: str) -> str:
    """Text after ``GENERATED_THEOREMS_MARKER``, or the whole module if the marker is absent."""
    idx = module.find(GENERATED_THEOREMS_MARKER)
    if idx < 0:
        return module.strip()
    return module[idx + len(GENERATED_THEOREMS_MARKER) :].lstrip()


def _sorry_count(text: str) -> int:
    return len(re.findall(r"\bsorry\b", text))


def _theorem_decl_count(text: str) -> int:
    return len(_THEOREM_DECL.findall(text))


def _merge_single_fence(prior_module: str, candidate_fence: str) -> str:
    """Replace whole module if the fence looks complete; else splice theorems after the marker."""
    prior = prior_module.strip()
    cand = candidate_fence.strip()
    if not cand:
        return prior
    if looks_like_full_lean_module(cand):
        return cand
    marker_idx = prior.find(GENERATED_THEOREMS_MARKER)
    if marker_idx < 0:
        return prior
    end = marker_idx + len(GENERATED_THEOREMS_MARKER)
    prefix = prior[:end].rstrip() + "\n"
    theorems = extract_theorem_block(cand)
    if not theorems:
        return prior
    return f"{prefix}{theorems}\n"


def _merge_quality_score(prior: str, merged: str, raw_fence: str) -> tuple[int, int, int, int]:
    """Lexicographic ordering: higher tuple is better.

    Tiers:
    - ``(-1, …)``: no change vs prior (discard).
    - ``(1, …)``: theorem splice; then minimize ``sorry``, maximize declaration count, then length.
    - ``(3, …)``: full-module replace; same secondary keys so a complete file beats splices.

    This avoids choosing a long all-``sorry`` sketch over a shorter fence that proves theorems
    (the run where eight ``sorry`` blocks outranked a single finished proof).
    """
    if merged == prior:
        return (-1, 0, 0, 0)
    is_full = raw_fence.strip() == merged.strip() and looks_like_full_lean_module(raw_fence)
    tier = 3 if is_full else 1
    sec = _theorem_section(merged)
    sorry_n = _sorry_count(sec)
    decl_n = _theorem_decl_count(sec)
    length = len(merged)
    return (tier, -sorry_n, decl_n, length)


def merge_prove_lean_response(prior_module: str, raw_llm_text: str) -> str:
    """Pick the best Lean fence and merge into the prior module (full replace or theorem splice).

    Considers every ```lean block in order. Fences are ranked by: full module vs splice, then
    fewest ``sorry``, most ``theorem``/``lemma`` heads, then longest merge.
    """
    prior = prior_module.strip()
    fences = lean_fences_in_order(raw_llm_text)
    if not fences:
        return prior
    best_score: tuple[int, int, int, int] = (-1, 0, 0, 0)
    best_merged = prior
    for fence in fences:
        merged = _merge_single_fence(prior, fence)
        score = _merge_quality_score(prior, merged, fence)
        if score > best_score:
            best_score = score
            best_merged = merged
    return best_merged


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

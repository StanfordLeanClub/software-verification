"""Tests for theorem classification: parser + bucket-validation.

The parser is `extract_classified_theorems`; the bucket validator is
`normalise_theorem_type`. Both are pure functions, no Lean / Claude
required.

This file is separate from `test_formalize.py` so the classification
policy can evolve independently. Touching `VALID_THEOREM_TYPES` should
fail tests here loudly.
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path


import formalize  # noqa: E402


class TestExtractClassifiedTheorems:
    """End-to-end parser behaviour over realistic Lean snippets."""

    def test_pbt_mined_recognised(self):
        src = textwrap.dedent("""
            -- @theorem_type: pbt_mined
            theorem foo_idempotent (x : Nat) : True := by sorry
        """)
        assert formalize.extract_classified_theorems(src) == [
            ("pbt_mined", "foo_idempotent")
        ]

    def test_refinement_recognised(self):
        src = textwrap.dedent("""
            -- @theorem_type: refinement
            theorem fast_refines_ref : Refines f g := by sorry
        """)
        assert formalize.extract_classified_theorems(src) == [
            ("refinement", "fast_refines_ref")
        ]

    def test_algebraic_recognised(self):
        src = textwrap.dedent("""
            -- @theorem_type: algebraic
            theorem mul_comm (a b : Nat) : a * b = b * a := by sorry
        """)
        assert formalize.extract_classified_theorems(src) == [
            ("algebraic", "mul_comm")
        ]

    def test_multiple_buckets_in_one_file(self):
        src = textwrap.dedent("""
            -- @theorem_type: pbt_mined
            theorem a (n : Nat) : n = n := by sorry

            -- @theorem_type: refinement
            theorem b : Refines f g := by sorry

            -- @theorem_type: algebraic
            theorem c (x y : Int) : x + y = y + x := by sorry
        """)
        result = formalize.extract_classified_theorems(src)
        assert result == [
            ("pbt_mined", "a"),
            ("refinement", "b"),
            ("algebraic", "c"),
        ]

    def test_unclassified_theorems_are_omitted(self):
        """Forcing every theorem to carry an explicit classification
        is a deliberate design choice: silent omission catches agent
        prompt non-compliance, defaulting silently would hide it."""
        src = textwrap.dedent("""
            -- @theorem_type: pbt_mined
            theorem classified : True := by sorry

            theorem missing_classification : True := by sorry
        """)
        result = formalize.extract_classified_theorems(src)
        assert result == [("pbt_mined", "classified")]

    def test_indented_classification_recognised(self):
        # Theorems within namespace blocks are commonly indented; the
        # parser must accept that.
        src = textwrap.dedent("""
            namespace X
              -- @theorem_type: algebraic
              theorem nested (n : Nat) : n + 0 = n := by sorry
            end X
        """)
        result = formalize.extract_classified_theorems(src)
        assert result == [("algebraic", "nested")]

    def test_unknown_bucket_passes_through_parser(self):
        # The parser is deliberately permissive — validation happens at
        # `normalise_theorem_type`. This separation lets us see what
        # buckets the agent attempted to use.
        src = textwrap.dedent("""
            -- @theorem_type: bogus_bucket
            theorem t : True := by sorry
        """)
        result = formalize.extract_classified_theorems(src)
        assert result == [("bogus_bucket", "t")]

    def test_doc_comment_between_marker_and_theorem_is_allowed(self):
        # Lean style often puts a `/-- docstring -/` between the
        # classification marker and the theorem. The parser allows
        # this — the marker still binds to the next theorem.
        src = textwrap.dedent("""
            -- @theorem_type: pbt_mined
            /-- A short description of what this theorem says. -/
            theorem with_docstring (n : Nat) : True := by sorry
        """)
        result = formalize.extract_classified_theorems(src)
        assert result == [("pbt_mined", "with_docstring")]

    def test_blank_line_between_marker_and_theorem_is_allowed(self):
        # Blank lines between marker and theorem are also tolerated.
        # The marker binds to the next theorem.
        src = textwrap.dedent("""
            -- @theorem_type: pbt_mined

            theorem with_blank : True := by sorry
        """)
        result = formalize.extract_classified_theorems(src)
        assert result == [("pbt_mined", "with_blank")]

    def test_second_marker_breaks_chain(self):
        # If two `-- @theorem_type:` markers appear in succession with
        # no theorem in between, the second marker takes precedence:
        # the first marker should NOT bind across the second.
        src = textwrap.dedent("""
            -- @theorem_type: pbt_mined
            -- @theorem_type: algebraic
            theorem t : True := by sorry
        """)
        result = formalize.extract_classified_theorems(src)
        # We expect only the second marker to win.
        assert result == [("algebraic", "t")]


class TestNormaliseTheoremType:
    """Validation policy that maps raw bucket strings to recognised ones."""

    def test_valid_buckets_pass_through(self):
        assert formalize.normalise_theorem_type("pbt_mined") == "pbt_mined"
        assert formalize.normalise_theorem_type("refinement") == "refinement"
        assert formalize.normalise_theorem_type("algebraic") == "algebraic"

    def test_unknown_bucket_normalised(self):
        assert formalize.normalise_theorem_type("bogus") == "unknown"
        assert formalize.normalise_theorem_type("") == "unknown"

    def test_complexity_not_a_theorem_bucket(self):
        # complexity is metadata only, not a theorem type. If the agent
        # mistakenly classifies a theorem as complexity, we normalise
        # to unknown so downstream filtering catches it.
        assert formalize.normalise_theorem_type("complexity") == "unknown"

    def test_termination_not_a_theorem_bucket(self):
        # termination is metadata, like complexity.
        assert formalize.normalise_theorem_type("termination") == "unknown"

    def test_case_sensitive(self):
        # We don't normalise case — the prompt specifies lowercase
        # bucket names exactly, and PBT_MINED (or PBT_Mined) is an
        # agent error worth flagging.
        assert formalize.normalise_theorem_type("PBT_MINED") == "unknown"
        assert formalize.normalise_theorem_type("Refinement") == "unknown"

    def test_valid_set_is_exactly_three(self):
        # Locking down the contract: if the corpus grows new buckets,
        # this test fails loudly so the schema-consumer audit happens.
        assert formalize.VALID_THEOREM_TYPES == frozenset(
            {"pbt_mined", "refinement", "algebraic"}
        )


class TestIntegration:
    """End-to-end: parser output piped through validator."""

    def test_mixed_valid_and_invalid_buckets(self):
        src = textwrap.dedent("""
            -- @theorem_type: pbt_mined
            theorem good : True := by sorry

            -- @theorem_type: refinement
            theorem also_good : True := by sorry

            -- @theorem_type: bogus
            theorem suspicious : True := by sorry
        """)
        parsed = formalize.extract_classified_theorems(src)
        normalised = [
            (formalize.normalise_theorem_type(t), n) for (t, n) in parsed
        ]
        assert normalised == [
            ("pbt_mined", "good"),
            ("refinement", "also_good"),
            ("unknown", "suspicious"),
        ]

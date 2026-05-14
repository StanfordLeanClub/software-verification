"""Unit tests for formalize.py.

These exercise the real pure-Python helpers — no mocking of the
functions under test. Subprocess-dependent paths (the Claude CLI
dispatch and `lake build` invocation in `formalize_one`) are covered
separately by a live smoke test against the installed Lean toolchain.
"""

from __future__ import annotations

import json
import sys
import textwrap
import threading
from pathlib import Path

import pytest


import formalize  # noqa: E402


# ---------------------------------------------------------------------------
# sanitise_segment
# ---------------------------------------------------------------------------


class TestSanitiseSegment:
    def test_simple_identifier_passes_through(self):
        assert formalize.sanitise_segment("requests") == "requests"

    def test_hyphen_replaced_with_underscore(self):
        assert formalize.sanitise_segment("python-dateutil") == "python_dateutil"

    def test_dots_replaced_with_underscore(self):
        assert formalize.sanitise_segment("foo.bar.baz") == "foo_bar_baz"

    def test_leading_digit_gets_underscore_prefix(self):
        assert formalize.sanitise_segment("1abc") == "_1abc"

    def test_leading_underscore_passes_through(self):
        assert formalize.sanitise_segment("_private") == "_private"

    def test_empty_string_becomes_underscore(self):
        assert formalize.sanitise_segment("") == "_"

    def test_only_special_chars_collapses_to_underscores(self):
        assert formalize.sanitise_segment("---") == "___"

    def test_mixed_valid_and_invalid(self):
        assert formalize.sanitise_segment("a@b!c") == "a_b_c"

    def test_unicode_letters_are_rejected(self):
        # Our policy is stricter than Lean's identifier rules: we replace
        # all non-[A-Za-z0-9_] chars. This is deliberate — generated
        # module paths should stay ASCII-clean for cross-platform safety.
        assert formalize.sanitise_segment("café") == "caf_"

    def test_digits_in_middle_are_kept(self):
        assert formalize.sanitise_segment("abc123def") == "abc123def"


# ---------------------------------------------------------------------------
# lean_namespace_for
# ---------------------------------------------------------------------------


class TestLeanNamespaceFor:
    def test_basic(self):
        assert (
            formalize.lean_namespace_for("requests", "a7f2b3c1")
            == "Spec.Properties.Requests.A7f2b3c1"
        )

    def test_package_with_hyphen_capitalised(self):
        # python-dateutil → Python_dateutil (only first char is touched).
        assert formalize.lean_namespace_for("python-dateutil", "abcd1234").startswith(
            "Spec.Properties.Python_dateutil."
        )

    def test_call_id_starting_with_digit(self):
        ns = formalize.lean_namespace_for("foo", "1abcdef0")
        # Sanitisation prefixes underscore, then we capitalise first char.
        # First char becomes underscore, which is non-alpha → islower()
        # is False so capitalisation is a no-op. Either way, we just need
        # the result to be a valid Lean namespace string.
        assert ns.startswith("Spec.Properties.Foo.")
        last = ns.split(".")[-1]
        assert last and (last[0].isalpha() or last[0] == "_")

    def test_uppercase_package_stays_uppercase(self):
        ns = formalize.lean_namespace_for("InquirerPy", "a7f2b3c1")
        assert ns == "Spec.Properties.InquirerPy.A7f2b3c1"


# ---------------------------------------------------------------------------
# extract_given_properties
# ---------------------------------------------------------------------------


class TestExtractGivenProperties:
    def test_simple_given(self):
        src = textwrap.dedent("""
            from hypothesis import given, strategies as st
            @given(st.integers())
            def test_foo(x):
                assert x == x
        """)
        assert formalize.extract_given_properties(src) == ["test_foo"]

    def test_attribute_form(self):
        src = textwrap.dedent("""
            import hypothesis
            @hypothesis.given(hypothesis.strategies.text())
            def test_bar(s):
                pass
        """)
        assert formalize.extract_given_properties(src) == ["test_bar"]

    def test_multiple_functions(self):
        src = textwrap.dedent("""
            from hypothesis import given, strategies as st
            @given(st.integers())
            def test_one(x):
                pass
            @given(st.text())
            def test_two(s):
                pass
        """)
        assert formalize.extract_given_properties(src) == ["test_one", "test_two"]

    def test_function_without_given_decorator_is_skipped(self):
        src = textwrap.dedent("""
            def helper(x):
                return x
            def test_no_decorator():
                assert True
        """)
        assert formalize.extract_given_properties(src) == []

    def test_unrelated_decorator_with_name_given_in_attribute_chain(self):
        # `@something.given(...)` matches because we check `attr == 'given'`.
        # This is a known false-positive risk; documenting via test.
        src = textwrap.dedent("""
            @notmehypothesis.given(123)
            def test_x():
                pass
        """)
        assert formalize.extract_given_properties(src) == ["test_x"]

    def test_settings_then_given_both_decorators(self):
        src = textwrap.dedent("""
            from hypothesis import given, settings, strategies as st
            @settings(max_examples=10)
            @given(st.integers())
            def test_combined(x):
                pass
        """)
        assert formalize.extract_given_properties(src) == ["test_combined"]

    def test_bare_name_decorator_does_not_count(self):
        # `@given` (no call) is not what we want — Hypothesis always
        # requires a call. The decorator is an `ast.Name`, not an
        # `ast.Call`, so we reject it.
        src = textwrap.dedent("""
            @given
            def test_y(x):
                pass
        """)
        assert formalize.extract_given_properties(src) == []

    def test_async_function_with_given(self):
        src = textwrap.dedent("""
            from hypothesis import given, strategies as st
            @given(st.integers())
            async def test_async(x):
                pass
        """)
        assert formalize.extract_given_properties(src) == ["test_async"]

    def test_nested_functions_are_ignored(self):
        # Only top-level functions count — we explicitly walk tree.body.
        src = textwrap.dedent("""
            from hypothesis import given, strategies as st
            def outer():
                @given(st.integers())
                def test_inner(x):
                    pass
        """)
        assert formalize.extract_given_properties(src) == []

    def test_syntax_error_raises_not_swallowed(self):
        with pytest.raises(SyntaxError):
            formalize.extract_given_properties("def broken(:")


# ---------------------------------------------------------------------------
# extract_pbt_from_bug_report
# ---------------------------------------------------------------------------


class TestExtractPbtFromBugReport:
    def test_happy_path(self):
        md = textwrap.dedent("""
            # Bug Report: foo

            **Severity**: High

            ## Property-Based Test

            ```python
            @given(st.integers())
            def test_blah(x):
                assert True
            ```

            ## Reproducing the Bug
        """)
        snippet = formalize.extract_pbt_from_bug_report(md)
        assert snippet is not None
        assert "@given(st.integers())" in snippet
        assert "test_blah" in snippet
        assert "## Reproducing" not in snippet

    def test_missing_section_returns_none(self):
        md = "# Bug Report: foo\n\n## Summary\nblah"
        assert formalize.extract_pbt_from_bug_report(md) is None

    def test_only_first_python_block_after_header_is_taken(self):
        md = textwrap.dedent("""
            ## Property-Based Test

            ```python
            first_block
            ```

            ## Reproducing the Bug

            ```python
            second_block
            ```
        """)
        snippet = formalize.extract_pbt_from_bug_report(md)
        assert snippet is not None
        assert "first_block" in snippet
        assert "second_block" not in snippet

    def test_non_python_fence_is_not_matched(self):
        md = textwrap.dedent("""
            ## Property-Based Test

            ```
            unfenced_block
            ```
        """)
        # Our regex requires ```python specifically.
        assert formalize.extract_pbt_from_bug_report(md) is None


# ---------------------------------------------------------------------------
# _find_marker
# ---------------------------------------------------------------------------


class TestFindMarker:
    def test_formalized_marker(self):
        text = "preamble\nFORMALIZED Spec/Properties/Foo/abc/test.lean\ntail"
        assert (
            formalize._find_marker(text, "FORMALIZED")
            == "Spec/Properties/Foo/abc/test.lean"
        )

    def test_hole_marker(self):
        text = "HOLE formalization_hole_x.md"
        assert formalize._find_marker(text, "HOLE") == "formalization_hole_x.md"

    def test_no_marker_returns_none(self):
        text = "nothing here.\nI formalised it though."
        assert formalize._find_marker(text, "FORMALIZED") is None
        assert formalize._find_marker(text, "HOLE") is None

    def test_marker_in_middle_of_line_not_matched(self):
        # The regex is anchored at line-start (modulo leading whitespace).
        text = "Result is FORMALIZED Spec/Properties/Foo/abc/test.lean"
        assert formalize._find_marker(text, "FORMALIZED") is None

    def test_marker_with_leading_whitespace_matches(self):
        text = "   FORMALIZED Spec/foo.lean"
        assert formalize._find_marker(text, "FORMALIZED") == "Spec/foo.lean"

    def test_case_sensitive(self):
        text = "formalized foo.lean"
        assert formalize._find_marker(text, "FORMALIZED") is None

    def test_empty_text_returns_none(self):
        assert formalize._find_marker("", "FORMALIZED") is None
        assert formalize._find_marker(None, "FORMALIZED") is None  # type: ignore[arg-type]

    def test_first_match_wins_when_multiple(self):
        text = "FORMALIZED first.lean\nFORMALIZED second.lean"
        assert formalize._find_marker(text, "FORMALIZED") == "first.lean"


# ---------------------------------------------------------------------------
# _call_id_for_bug_report
# ---------------------------------------------------------------------------


class TestCallIdForBugReport:
    def test_happy_path(self, tmp_path: Path):
        pkg_dir = tmp_path / "json"
        pkg_dir.mkdir()
        mappings = pkg_dir / "call_mappings.jsonl"
        mappings.write_text(
            json.dumps({
                "call_id": "abc12345",
                "module": "json",
                "bug_reports": ["bug_report_json_loads_2025-01-01_00-00_aaaa.md"],
            }) + "\n",
            encoding="utf-8",
        )
        assert (
            formalize._call_id_for_bug_report(
                pkg_dir, "bug_report_json_loads_2025-01-01_00-00_aaaa.md"
            )
            == "abc12345"
        )

    def test_missing_mappings_file_returns_none(self, tmp_path: Path):
        pkg_dir = tmp_path / "empty"
        pkg_dir.mkdir()
        assert formalize._call_id_for_bug_report(pkg_dir, "anything.md") is None

    def test_unknown_bug_report_returns_none(self, tmp_path: Path):
        pkg_dir = tmp_path / "json"
        pkg_dir.mkdir()
        (pkg_dir / "call_mappings.jsonl").write_text(
            json.dumps({"call_id": "abc", "bug_reports": ["other.md"]}) + "\n",
            encoding="utf-8",
        )
        assert formalize._call_id_for_bug_report(pkg_dir, "missing.md") is None

    def test_blank_lines_are_skipped(self, tmp_path: Path):
        pkg_dir = tmp_path / "json"
        pkg_dir.mkdir()
        (pkg_dir / "call_mappings.jsonl").write_text(
            "\n\n"
            + json.dumps({"call_id": "xyz", "bug_reports": ["br.md"]})
            + "\n\n",
            encoding="utf-8",
        )
        assert formalize._call_id_for_bug_report(pkg_dir, "br.md") == "xyz"


# ---------------------------------------------------------------------------
# get_completed_keys
# ---------------------------------------------------------------------------


class TestGetCompletedKeys:
    def test_no_file_returns_empty(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(formalize, "RESULTS_JSONL", tmp_path / "missing.jsonl")
        assert formalize.get_completed_keys() == set()

    def test_multiple_records(self, tmp_path: Path, monkeypatch):
        f = tmp_path / "r.jsonl"
        f.write_text(
            json.dumps({"package": "a", "call_id": "1", "property_name": "p1"}) + "\n"
            + json.dumps({"package": "b", "call_id": "2", "property_name": "p2"}) + "\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(formalize, "RESULTS_JSONL", f)
        keys = formalize.get_completed_keys()
        assert keys == {("a", "1", "p1"), ("b", "2", "p2")}

    def test_skips_blank_lines(self, tmp_path: Path, monkeypatch):
        f = tmp_path / "r.jsonl"
        f.write_text(
            "\n"
            + json.dumps({"package": "x", "call_id": "y", "property_name": "z"})
            + "\n\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(formalize, "RESULTS_JSONL", f)
        assert formalize.get_completed_keys() == {("x", "y", "z")}


# ---------------------------------------------------------------------------
# enumerate_properties
# ---------------------------------------------------------------------------


class TestEnumerateProperties:
    def _make_results(self, root: Path) -> Path:
        results = root / "results"
        results.mkdir()
        # Package alpha: aux_files only.
        pkg_a = results / "alpha"
        (pkg_a / "aux_files" / "00000001").mkdir(parents=True)
        (pkg_a / "aux_files" / "00000001" / "test_thing.py").write_text(
            "from hypothesis import given, strategies as st\n"
            "@given(st.integers())\n"
            "def test_alpha_one(x):\n    pass\n",
            encoding="utf-8",
        )
        # Package beta: bug report referenced by call_mappings.
        pkg_b = results / "beta"
        (pkg_b / "bug_reports").mkdir(parents=True)
        (pkg_b / "bug_reports" / "bug_report_beta_x_2025-01-01_00-00_bbbb.md").write_text(
            "## Property-Based Test\n\n```python\n"
            "from hypothesis import given, strategies as st\n"
            "@given(st.text())\n"
            "def test_beta_one(s):\n    pass\n"
            "```\n",
            encoding="utf-8",
        )
        (pkg_b / "call_mappings.jsonl").write_text(
            json.dumps({
                "call_id": "bbbbbbbb",
                "module": "beta",
                "bug_reports": ["bug_report_beta_x_2025-01-01_00-00_bbbb.md"],
            }) + "\n",
            encoding="utf-8",
        )
        return results

    def test_missing_results_dir_exits(self, tmp_path: Path):
        with pytest.raises(SystemExit):
            list(formalize.enumerate_properties(tmp_path / "missing", None))

    def test_aux_files_property_yielded(self, tmp_path: Path):
        results = self._make_results(tmp_path)
        tuples = list(formalize.enumerate_properties(results, None))
        aux = [t for t in tuples if t[0] == "alpha"]
        assert len(aux) == 1
        pkg, cid, src, name = aux[0]
        assert (pkg, cid, name) == ("alpha", "00000001", "test_alpha_one")
        assert src.name == "test_thing.py"

    def test_bug_report_property_yielded_with_extracted_file(self, tmp_path: Path):
        results = self._make_results(tmp_path)
        tuples = list(formalize.enumerate_properties(results, None))
        beta = [t for t in tuples if t[0] == "beta"]
        assert len(beta) == 1
        pkg, cid, src, name = beta[0]
        # The call_id should come from call_mappings.jsonl.
        assert (pkg, cid, name) == ("beta", "bbbbbbbb", "test_beta_one")
        # And the extracted file should exist with the PBT contents.
        assert src.exists()
        assert "test_beta_one" in src.read_text(encoding="utf-8")

    def test_package_filter(self, tmp_path: Path):
        results = self._make_results(tmp_path)
        tuples = list(formalize.enumerate_properties(results, "alpha"))
        assert {t[0] for t in tuples} == {"alpha"}

    def test_aux_files_wins_when_property_appears_in_both_sources(self, tmp_path: Path):
        """A property that lives both in aux_files/*.py AND in a bug
        report's PBT block should yield exactly once, with the
        aux_files source path (full context, not the redacted snippet).
        """
        results = tmp_path / "results"
        pkg = results / "delta"
        (pkg / "aux_files" / "abcd1234").mkdir(parents=True)
        original_test = pkg / "aux_files" / "abcd1234" / "test_delta_props.py"
        original_test.write_text(
            "import helper\n"
            "from hypothesis import given, strategies as st\n"
            "@given(st.integers())\n"
            "def test_dup(x):\n    helper.do_stuff(x)\n    assert True\n",
            encoding="utf-8",
        )
        (pkg / "bug_reports").mkdir()
        (pkg / "bug_reports" / "bug_report_delta_dup_2025-01-01_00-00_dddd.md").write_text(
            "## Property-Based Test\n\n```python\n"
            "from hypothesis import given, strategies as st\n"
            "@given(st.integers())\n"
            "def test_dup(x):\n    assert True\n"
            "```\n",
            encoding="utf-8",
        )
        (pkg / "call_mappings.jsonl").write_text(
            json.dumps({
                "call_id": "abcd1234",
                "module": "delta",
                "bug_reports": ["bug_report_delta_dup_2025-01-01_00-00_dddd.md"],
            }) + "\n",
            encoding="utf-8",
        )

        tuples = list(formalize.enumerate_properties(results, None))
        assert len(tuples) == 1
        pkg_name, call_id, src, prop = tuples[0]
        assert (pkg_name, call_id, prop) == ("delta", "abcd1234", "test_dup")
        # aux_files wins — source is the original file, not the .extracted.py
        assert src == original_test
        assert not src.name.endswith(".extracted.py")

    def test_extracted_py_in_aux_files_is_not_picked_up(self, tmp_path: Path):
        """Round-trip robustness: if a prior run left a *.extracted.py file in
        aux_files (e.g. from a bug-report extraction), the aux_files glob
        on a subsequent run must skip it. Otherwise the property gets
        yielded twice across runs and the bug-report-vs-aux-files dedup
        breaks.
        """
        results = tmp_path / "results"
        pkg = results / "epsilon"
        (pkg / "aux_files" / "eeee0000").mkdir(parents=True)
        (pkg / "aux_files" / "eeee0000" / "bug_report_x.extracted.py").write_text(
            "from hypothesis import given, strategies as st\n"
            "@given(st.integers())\n"
            "def test_round_trip(x):\n    assert True\n",
            encoding="utf-8",
        )
        # No bug_reports/ on this run — only the orphan .extracted.py
        # left by a previous run. We must NOT yield it.
        tuples = list(formalize.enumerate_properties(results, None))
        assert tuples == []

    def test_two_different_properties_in_same_call_both_yielded(self, tmp_path: Path):
        """Dedup must not be over-aggressive: two distinct property names
        within the same (pkg, call_id) should both yield.
        """
        results = tmp_path / "results"
        pkg = results / "zeta"
        (pkg / "aux_files" / "ffff1111").mkdir(parents=True)
        (pkg / "aux_files" / "ffff1111" / "test_zeta.py").write_text(
            "from hypothesis import given, strategies as st\n"
            "@given(st.integers())\n"
            "def test_one(x):\n    assert True\n"
            "@given(st.text())\n"
            "def test_two(s):\n    assert True\n",
            encoding="utf-8",
        )
        tuples = list(formalize.enumerate_properties(results, None))
        names = sorted(t[3] for t in tuples)
        assert names == ["test_one", "test_two"]

    def test_bug_report_without_call_mapping_uses_fallback_cid(self, tmp_path: Path):
        # No call_mappings.jsonl → fallback "from_bug_report".
        results = tmp_path / "results"
        pkg = results / "gamma" / "bug_reports"
        pkg.mkdir(parents=True)
        (pkg / "bug_report_g_2025-01-01_00-00_gggg.md").write_text(
            "## Property-Based Test\n\n```python\n"
            "from hypothesis import given, strategies as st\n"
            "@given(st.integers())\n"
            "def test_g(x):\n    pass\n"
            "```\n",
            encoding="utf-8",
        )
        tuples = list(formalize.enumerate_properties(results, None))
        assert len(tuples) == 1
        assert tuples[0][1] == "from_bug_report"


# ---------------------------------------------------------------------------
# regenerate_spec_root
# ---------------------------------------------------------------------------


class TestRegenerateSpecRoot:
    def _setup_project(self, root: Path) -> tuple[Path, Path, Path]:
        proj = root / "lean-project"
        props = proj / "Spec" / "Properties"
        props.mkdir(parents=True)
        spec = proj / "Spec.lean"
        spec.write_text(
            "import Spec.Common\n-- IMPORTS_BEGIN\n-- IMPORTS_END\n",
            encoding="utf-8",
        )
        return proj, props, spec

    def test_no_property_files_yields_empty_block(self, tmp_path: Path, monkeypatch):
        proj, props, spec = self._setup_project(tmp_path)
        monkeypatch.setattr(formalize, "LEAN_PROJECT_DIR", proj)
        monkeypatch.setattr(formalize, "PROPERTIES_DIR", props)
        monkeypatch.setattr(formalize, "SPEC_ROOT_FILE", spec)
        n = formalize.regenerate_spec_root()
        assert n == 0
        body = spec.read_text(encoding="utf-8")
        assert "-- IMPORTS_BEGIN\n-- IMPORTS_END" in body

    def test_includes_nested_property_files(self, tmp_path: Path, monkeypatch):
        proj, props, spec = self._setup_project(tmp_path)
        (props / "Pkg" / "Cid").mkdir(parents=True)
        (props / "Pkg" / "Cid" / "test_one.lean").write_text("-- stub")
        (props / "Pkg" / "Cid" / "test_two.lean").write_text("-- stub")
        monkeypatch.setattr(formalize, "LEAN_PROJECT_DIR", proj)
        monkeypatch.setattr(formalize, "PROPERTIES_DIR", props)
        monkeypatch.setattr(formalize, "SPEC_ROOT_FILE", spec)
        n = formalize.regenerate_spec_root()
        assert n == 2
        body = spec.read_text(encoding="utf-8")
        assert "import Spec.Properties.Pkg.Cid.test_one" in body
        assert "import Spec.Properties.Pkg.Cid.test_two" in body

    def test_missing_sentinels_exits(self, tmp_path: Path, monkeypatch):
        proj, props, spec = self._setup_project(tmp_path)
        spec.write_text("import Spec.Common\n", encoding="utf-8")
        monkeypatch.setattr(formalize, "LEAN_PROJECT_DIR", proj)
        monkeypatch.setattr(formalize, "PROPERTIES_DIR", props)
        monkeypatch.setattr(formalize, "SPEC_ROOT_FILE", spec)
        with pytest.raises(SystemExit):
            formalize.regenerate_spec_root()

    def test_idempotent(self, tmp_path: Path, monkeypatch):
        proj, props, spec = self._setup_project(tmp_path)
        (props / "X" / "Y").mkdir(parents=True)
        (props / "X" / "Y" / "f.lean").write_text("-- stub")
        monkeypatch.setattr(formalize, "LEAN_PROJECT_DIR", proj)
        monkeypatch.setattr(formalize, "PROPERTIES_DIR", props)
        monkeypatch.setattr(formalize, "SPEC_ROOT_FILE", spec)
        formalize.regenerate_spec_root()
        first = spec.read_text(encoding="utf-8")
        formalize.regenerate_spec_root()
        assert spec.read_text(encoding="utf-8") == first

    def test_imports_are_sorted_for_determinism(self, tmp_path: Path, monkeypatch):
        # rglob() iteration order is filesystem-dependent — we explicitly
        # sort in regenerate_spec_root(). Verify that.
        proj, props, spec = self._setup_project(tmp_path)
        for n in ["z.lean", "a.lean", "m.lean"]:
            (props / n).write_text("-- stub")
        monkeypatch.setattr(formalize, "LEAN_PROJECT_DIR", proj)
        monkeypatch.setattr(formalize, "PROPERTIES_DIR", props)
        monkeypatch.setattr(formalize, "SPEC_ROOT_FILE", spec)
        formalize.regenerate_spec_root()
        body = spec.read_text(encoding="utf-8")
        a = body.index("Properties.a")
        m = body.index("Properties.m")
        z = body.index("Properties.z")
        assert a < m < z


# ---------------------------------------------------------------------------
# append_result (concurrency: lines must not interleave)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# extract_given_properties_with_strategies
# ---------------------------------------------------------------------------


class TestExtractGivenPropertiesWithStrategies:
    def test_single_arg_strategy(self):
        src = textwrap.dedent("""
            from hypothesis import given, strategies as st
            @given(st.integers())
            def test_foo(x):
                pass
        """)
        result = formalize.extract_given_properties_with_strategies(src)
        assert result == [("test_foo", "st.integers()")]

    def test_multi_arg_strategy(self):
        src = textwrap.dedent("""
            from hypothesis import given, strategies as st
            @given(st.integers(), st.text())
            def test_two(x, s):
                pass
        """)
        result = formalize.extract_given_properties_with_strategies(src)
        assert len(result) == 1
        name, strat = result[0]
        assert name == "test_two"
        assert "st.integers()" in strat
        assert "st.text()" in strat

    def test_keyword_strategy(self):
        src = textwrap.dedent("""
            from hypothesis import given, strategies as st
            @given(x=st.integers(min_value=0))
            def test_kw(x):
                pass
        """)
        result = formalize.extract_given_properties_with_strategies(src)
        assert len(result) == 1
        name, strat = result[0]
        assert name == "test_kw"
        assert strat == "x=st.integers(min_value=0)"


# ---------------------------------------------------------------------------
# infer_target_function
# ---------------------------------------------------------------------------


class TestInferTargetFunction:
    def test_finds_imported_function_called_in_body(self, tmp_path: Path):
        src = tmp_path / "test_x.py"
        src.write_text(textwrap.dedent("""
            from hypothesis import given, strategies as st
            from json import loads
            @given(st.text())
            def test_loads(s):
                try:
                    result = loads(s)
                except Exception:
                    pass
        """), encoding="utf-8")
        assert formalize.infer_target_function(src, "test_loads") == "json.loads"

    def test_attribute_access(self, tmp_path: Path):
        src = tmp_path / "test_x.py"
        src.write_text(textwrap.dedent("""
            from hypothesis import given, strategies as st
            import json
            @given(st.text())
            def test_dumps(s):
                result = json.dumps([s])
        """), encoding="utf-8")
        assert formalize.infer_target_function(src, "test_dumps") == "json.dumps"

    def test_returns_none_when_test_function_missing(self, tmp_path: Path):
        src = tmp_path / "test_x.py"
        src.write_text("def something(): pass", encoding="utf-8")
        assert formalize.infer_target_function(src, "missing") is None

    def test_returns_none_when_no_imported_call(self, tmp_path: Path):
        src = tmp_path / "test_x.py"
        src.write_text(textwrap.dedent("""
            from hypothesis import given, strategies as st
            @given(st.integers())
            def test_local(x):
                helper = x + 1
                assert helper > x
        """), encoding="utf-8")
        # `assert` calls are not `Call` nodes; no imported function is invoked.
        # `helper` is a local Name, not a Call.
        assert formalize.infer_target_function(src, "test_local") is None

    def test_returns_most_common_candidate(self, tmp_path: Path):
        src = tmp_path / "test_x.py"
        src.write_text(textwrap.dedent("""
            from hypothesis import given, strategies as st
            from json import loads, dumps
            @given(st.text())
            def test_round_trip(s):
                x = loads(s)
                y = loads(s)  # called twice
                z = dumps(x)
        """), encoding="utf-8")
        # `loads` is called twice, `dumps` once. Most common wins.
        assert formalize.infer_target_function(src, "test_round_trip") == "json.loads"

    def test_syntax_error_in_source_returns_none(self, tmp_path: Path):
        src = tmp_path / "broken.py"
        src.write_text("def broken(:", encoding="utf-8")
        assert formalize.infer_target_function(src, "anything") is None


# ---------------------------------------------------------------------------
# find_any_marker
# ---------------------------------------------------------------------------


class TestFindAnyMarker:
    def test_formalized(self):
        marker, path = formalize.find_any_marker(
            "blah\nFORMALIZED foo/bar.lean\n"
        )
        assert (marker, path) == ("FORMALIZED", "foo/bar.lean")

    def test_translation_hole(self):
        marker, path = formalize.find_any_marker(
            "\n  TRANSLATION_HOLE some/file.md\n"
        )
        assert (marker, path) == ("TRANSLATION_HOLE", "some/file.md")

    def test_translation_disagreement(self):
        marker, path = formalize.find_any_marker(
            "TRANSLATION_DISAGREEMENT diff.md"
        )
        assert (marker, path) == ("TRANSLATION_DISAGREEMENT", "diff.md")

    def test_all_theorems_hole(self):
        marker, path = formalize.find_any_marker(
            "tests\nALL_THEOREMS_HOLE theorem_hole_x.md\nend"
        )
        assert (marker, path) == ("ALL_THEOREMS_HOLE", "theorem_hole_x.md")

    def test_none_when_no_marker(self):
        assert formalize.find_any_marker("nothing here") == (None, None)

    def test_first_listed_marker_wins(self):
        # FORMALIZED is the first marker in MARKERS, so if both appear it wins.
        text = "TRANSLATION_HOLE a.md\nFORMALIZED b.lean\n"
        marker, path = formalize.find_any_marker(text)
        assert marker == "FORMALIZED"
        assert path == "b.lean"


# ---------------------------------------------------------------------------
# extract_classified_theorems
# ---------------------------------------------------------------------------


class TestExtractClassifiedTheorems:
    def test_single_theorem(self):
        src = textwrap.dedent("""
            import Spec.Common
            namespace Spec.Properties.Foo.Bar
            -- @theorem_type: pbt_mined
            theorem foo_idempotent (x : Nat) : True := by sorry
            end Spec.Properties.Foo.Bar
        """)
        result = formalize.extract_classified_theorems(src)
        assert result == [("pbt_mined", "foo_idempotent")]

    def test_multiple_theorems_different_buckets(self):
        src = textwrap.dedent("""
            -- @theorem_type: pbt_mined
            theorem a (n : Nat) : n = n := by sorry
            -- @theorem_type: algebraic
            theorem b (n : Nat) : n + 0 = n := by sorry
            -- @theorem_type: refinement
            theorem c : Refines f g := by sorry
        """)
        result = formalize.extract_classified_theorems(src)
        assert result == [
            ("pbt_mined", "a"),
            ("algebraic", "b"),
            ("refinement", "c"),
        ]

    def test_theorems_without_classification_are_omitted(self):
        # A theorem without the @theorem_type comment is dropped — this
        # forces the agent to classify everything explicitly.
        src = textwrap.dedent("""
            -- @theorem_type: pbt_mined
            theorem a : True := by sorry
            theorem b_uncategorized : True := by sorry
        """)
        result = formalize.extract_classified_theorems(src)
        assert result == [("pbt_mined", "a")]

    def test_indented_comment_and_theorem(self):
        # The agent might indent inside a namespace block.
        src = textwrap.dedent("""
            namespace X
              -- @theorem_type: algebraic
              theorem nested : True := by sorry
            end X
        """)
        result = formalize.extract_classified_theorems(src)
        assert result == [("algebraic", "nested")]

    def test_unknown_bucket_is_returned_verbatim(self):
        # Validation against VALID_THEOREM_TYPES happens at the
        # orchestrator level, not the parser — the parser is dumb so the
        # orchestrator can record "unknown bucket" warnings.
        src = textwrap.dedent("""
            -- @theorem_type: bogus_bucket
            theorem t : True := by sorry
        """)
        result = formalize.extract_classified_theorems(src)
        assert result == [("bogus_bucket", "t")]


# ---------------------------------------------------------------------------
# _parse_metadata_field
# ---------------------------------------------------------------------------


class TestParseMetadataField:
    def test_top_level_field(self):
        text = textwrap.dedent("""
            /-
            Function: foo
            complexity_from_docstring: O(n log n)
            -/
        """)
        assert formalize._parse_metadata_field(
            text, "complexity_from_docstring"
        ) == "O(n log n)"

    def test_top_level_field_quoted(self):
        text = textwrap.dedent("""
            /-
            complexity_from_docstring: "O(n^2)"
            -/
        """)
        assert formalize._parse_metadata_field(
            text, "complexity_from_docstring"
        ) == "O(n^2)"

    def test_nested_field(self):
        text = textwrap.dedent("""
            /-
            Termination:
              strategy: well_founded
              measure: b.natAbs
              python_origin: recursion
            -/
        """)
        assert formalize._parse_metadata_field(
            text, "Termination", "strategy"
        ) == "well_founded"
        assert formalize._parse_metadata_field(
            text, "Termination", "measure"
        ) == "b.natAbs"

    def test_missing_field_returns_none(self):
        text = "/-\nFunction: foo\n-/"
        assert formalize._parse_metadata_field(text, "missing") is None

    def test_null_value_returns_none(self):
        text = "/-\ncomplexity_from_docstring: null\n-/"
        assert formalize._parse_metadata_field(
            text, "complexity_from_docstring"
        ) is None


# ---------------------------------------------------------------------------
# _classify_translation_hole
# ---------------------------------------------------------------------------


class TestClassifyTranslationHole:
    def test_io_reason_maps_to_translation_hole(self, tmp_path: Path):
        f = tmp_path / "h.md"
        f.write_text("**Reason**: io\n\nblah", encoding="utf-8")
        assert formalize._classify_translation_hole(str(f)) == "translation_hole"

    def test_non_json_reason_maps_specifically(self, tmp_path: Path):
        f = tmp_path / "h.md"
        f.write_text("**Reason**: non_json_input_domain\n", encoding="utf-8")
        assert (
            formalize._classify_translation_hole(str(f))
            == "non_json_input_domain"
        )

    def test_python_non_deterministic_maps_specifically(self, tmp_path: Path):
        f = tmp_path / "h.md"
        f.write_text("**Reason**: python_non_deterministic", encoding="utf-8")
        assert (
            formalize._classify_translation_hole(str(f))
            == "python_non_deterministic"
        )

    def test_unknown_reason_defaults_to_translation_hole(self, tmp_path: Path):
        f = tmp_path / "h.md"
        f.write_text("**Reason**: martian_invasion\n", encoding="utf-8")
        assert formalize._classify_translation_hole(str(f)) == "translation_hole"

    def test_missing_file_defaults(self):
        assert (
            formalize._classify_translation_hole("/nonexistent/path.md")
            == "translation_hole"
        )

    def test_none_input(self):
        assert formalize._classify_translation_hole(None) == "translation_hole"


# ---------------------------------------------------------------------------
# regenerate_spec_root: Runner files are excluded
# ---------------------------------------------------------------------------


class TestRegenerateSpecRootExcludesRunners:
    def test_runner_files_are_not_imported(self, tmp_path: Path, monkeypatch):
        proj = tmp_path / "lean-project"
        props = proj / "Spec" / "Properties"
        props.mkdir(parents=True)
        spec = proj / "Spec.lean"
        spec.write_text(
            "import Spec.Common\n-- IMPORTS_BEGIN\n-- IMPORTS_END\n",
            encoding="utf-8",
        )
        (props / "Pkg" / "Cid").mkdir(parents=True)
        (props / "Pkg" / "Cid" / "MyFn.lean").write_text("-- stub")
        (props / "Pkg" / "Cid" / "MyFn_Runner.lean").write_text("-- stub")

        monkeypatch.setattr(formalize, "LEAN_PROJECT_DIR", proj)
        monkeypatch.setattr(formalize, "PROPERTIES_DIR", props)
        monkeypatch.setattr(formalize, "SPEC_ROOT_FILE", spec)
        n = formalize.regenerate_spec_root()
        assert n == 1
        body = spec.read_text(encoding="utf-8")
        assert "Spec.Properties.Pkg.Cid.MyFn" in body
        assert "Spec.Properties.Pkg.Cid.MyFn_Runner" not in body


class TestBugReportTargetExtraction:
    """The bug-report-dedup correctness depends on extracting the
    sanitised-target portion of the filename. If this drifts, surfaced
    bugs get duplicated (over-counting) or merged incorrectly."""

    def test_standard_filename(self):
        assert formalize._bug_report_target_from_filename(
            "bug_report_json_loads_2025-01-02_14-30_a7f2.md"
        ) == "json_loads"

    def test_target_with_underscores(self):
        assert formalize._bug_report_target_from_filename(
            "bug_report_requests_sessions_prepare_url_2025-08-18_22-02_yvrj.md"
        ) == "requests_sessions_prepare_url"

    def test_different_timestamps_same_target(self):
        # Two reports for the same target with different times should
        # extract the same target — this is the case that previously
        # caused dedup to miss everything.
        a = formalize._bug_report_target_from_filename(
            "bug_report_foo_2025-01-01_10-00_aaaa.md"
        )
        b = formalize._bug_report_target_from_filename(
            "bug_report_foo_2025-12-31_23-59_zzzz.md"
        )
        assert a == b == "foo"

    def test_malformed_filename_returns_none(self):
        # Missing timestamp / wrong shape / wrong prefix.
        assert formalize._bug_report_target_from_filename("not_a_bug_report.md") is None
        assert formalize._bug_report_target_from_filename(
            "bug_report_missing_timestamp.md"
        ) is None
        assert formalize._bug_report_target_from_filename(
            "bug_report_x_2025-01-01_too-short.md"
        ) is None

    def test_existing_bug_report_targets(self, tmp_path: Path):
        pkg = tmp_path / "pkg"
        (pkg / "bug_reports").mkdir(parents=True)
        (pkg / "bug_reports" / "bug_report_a_2025-01-01_10-00_aaaa.md").write_text(
            "x", encoding="utf-8"
        )
        (pkg / "bug_reports" / "bug_report_b_2025-01-02_10-00_bbbb.md").write_text(
            "x", encoding="utf-8"
        )
        (pkg / "bug_reports" / "bug_report_a_2025-06-01_10-00_cccc.md").write_text(
            "x", encoding="utf-8"
        )  # duplicate target
        out = formalize._existing_bug_report_targets(pkg)
        assert out == {"a", "b"}

    def test_existing_targets_returns_empty_for_no_dir(self, tmp_path: Path):
        pkg = tmp_path / "empty_pkg"
        pkg.mkdir()
        assert formalize._existing_bug_report_targets(pkg) == set()


class TestAppendResult:
    def test_concurrent_appends_produce_valid_jsonl(self, tmp_path: Path, monkeypatch):
        jsonl = tmp_path / "r.jsonl"
        monkeypatch.setattr(formalize, "RESULTS_JSONL", jsonl)

        def worker(i: int):
            formalize.append_result({"i": i, "data": "x" * 200})

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # Every line should be valid JSON, exactly 50 of them.
        with jsonl.open(encoding="utf-8") as f:
            lines = [json.loads(line) for line in f if line.strip()]
        assert len(lines) == 50
        assert sorted(r["i"] for r in lines) == list(range(50))

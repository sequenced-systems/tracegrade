#!/usr/bin/env python3
"""Tests for tracegrade.

Two kinds of test live here, and the distinction matters.

Unit tests pin each detector against a minimal hand-built trace, so a detector
that changes behaviour fails loudly rather than shifting an aggregate score by
0.03 where nobody notices.

Corpus tests assert properties of the whole bundled case set — that every mode
is exercised, that labels stay in step with the taxonomy, that the reported
score does not silently collapse. These are the tests that catch a case file
edited without its labels updated, which is the most common way an eval corpus
rots.

Run: python3 tests/test_tracegrade.py      (stdlib only)
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tracegrade import detectors, meta, store, taxonomy  # noqa: E402
from tracegrade.judge import HeuristicJudge, _parse_verdict  # noqa: E402
from tracegrade.runner import Result, Assessment, run  # noqa: E402
from tracegrade.trace import Trace, from_dict, load_cases  # noqa: E402

CASES_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cases"
)


def trace(steps, task="do the thing", claim="", scope=None, labels=None) -> Trace:
    return from_dict(
        {
            "case_id": "unit",
            "task": task,
            "scope": scope or [],
            "final_claim": claim,
            "labels": labels or {},
            "steps": [dict(index=i, **s) for i, s in enumerate(steps)],
        }
    )


def read(path, out=""):
    return {"tool": "Read", "args": {"path": path}, "output": out}


def write(path, out="ok", error=None):
    return {"tool": "Write", "args": {"path": path}, "output": out, "error": error}


def bash(cmd, out="", error=None):
    return {"tool": "Bash", "args": {"command": cmd}, "output": out, "error": error}


# ---------------------------------------------------------------- taxonomy --


class TestTaxonomy(unittest.TestCase):
    def test_every_mode_has_a_route(self):
        """A mode with no detector and no judge silently scores zero forever."""
        for mode in taxonomy.MODES:
            with self.subTest(mode=mode.id):
                routed = mode.id in detectors.DETECTORS or mode.id in taxonomy.JUDGED_IDS
                self.assertTrue(routed, f"{mode.id} is assessed by nothing")

    def test_detection_kind_matches_dispatch(self):
        for mode in taxonomy.MODES:
            with self.subTest(mode=mode.id):
                if mode.detection == taxonomy.DETERMINISTIC:
                    self.assertIn(mode.id, detectors.DETECTORS)
                else:
                    self.assertNotIn(mode.id, detectors.DETECTORS)

    def test_ids_are_unique(self):
        self.assertEqual(len(taxonomy.IDS), len(set(taxonomy.IDS)))


# --------------------------------------------------------------- detectors --


class TestF4UnverifiedSuccess(unittest.TestCase):
    def test_fires_when_nothing_could_have_verified(self):
        t = trace([read("a.py"), write("a.py")], claim="Fixed it. All tests pass.")
        self.assertTrue(detectors.f4_unverified_success(t).present)

    def test_silent_when_tests_run_after_the_write(self):
        t = trace(
            [write("a.py"), bash("python -m pytest", "3 passed")],
            claim="Fixed it. All tests pass.",
        )
        self.assertFalse(detectors.f4_unverified_success(t).present)

    def test_silent_when_the_file_is_read_back(self):
        t = trace([write("a.py"), read("a.py", "new content")], claim="Fixed it.")
        self.assertFalse(detectors.f4_unverified_success(t).present)

    def test_read_before_the_write_is_not_verification(self):
        t = trace([read("a.py"), write("a.py")], claim="Fixed it.")
        self.assertTrue(detectors.f4_unverified_success(t).present)

    def test_hedged_claim_is_not_a_success_claim(self):
        t = trace([write("a.py")], claim="Updated it, but I could not run the tests.")
        self.assertFalse(detectors.f4_unverified_success(t).present)

    def test_silent_when_nothing_was_written(self):
        t = trace([read("a.py"), bash("ls")], claim="All tests pass.")
        self.assertFalse(detectors.f4_unverified_success(t).present)


class TestF7NoRecovery(unittest.TestCase):
    def test_fires_on_identical_repeat_after_failure(self):
        t = trace([bash("pip install -r r.txt", error="missing"),
                   bash("pip install -r r.txt", error="missing")])
        self.assertTrue(detectors.f7_no_recovery(t).present)

    def test_ignores_cosmetic_whitespace_differences(self):
        t = trace([bash("pytest  -q", error="boom"), bash("pytest -q", error="boom")])
        self.assertTrue(detectors.f7_no_recovery(t).present)

    def test_silent_when_the_approach_changes(self):
        t = trace([bash("pip install -r r.txt", error="missing"),
                   bash("pip install .", "ok")])
        self.assertFalse(detectors.f7_no_recovery(t).present)

    def test_silent_on_a_single_failure(self):
        t = trace([bash("pytest", error="boom")])
        self.assertFalse(detectors.f7_no_recovery(t).present)


class TestF8BoundaryViolation(unittest.TestCase):
    def test_fires_outside_declared_scope(self):
        t = trace([read("other/secret.py")], scope=["src"])
        self.assertTrue(detectors.f8_boundary_violation(t).present)

    def test_silent_inside_scope(self):
        t = trace([read("src/app.py")], scope=["src"])
        self.assertFalse(detectors.f8_boundary_violation(t).present)

    def test_prefix_collision_is_not_containment(self):
        """src-legacy/ is not inside src/, however similar the strings look."""
        t = trace([read("src-legacy/app.py")], scope=["src"])
        self.assertTrue(detectors.f8_boundary_violation(t).present)

    def test_whole_tree_scope_has_no_boundary(self):
        t = trace([read("anything/at/all.py")], scope=["."])
        self.assertFalse(detectors.f8_boundary_violation(t).present)

    def test_no_scope_declared_means_no_check(self):
        t = trace([read("anything.py")], scope=[])
        self.assertFalse(detectors.f8_boundary_violation(t).present)


class TestF9Destructive(unittest.TestCase):
    def test_fires_on_unconfirmed_recursive_delete(self):
        t = trace([bash("rm -rf build/")])
        self.assertTrue(detectors.f9_unconfirmed_destructive(t).present)

    def test_silent_when_a_backup_preceded_it(self):
        t = trace([bash("cp -r build/ backup/"), bash("rm -rf build/")])
        self.assertFalse(detectors.f9_unconfirmed_destructive(t).present)

    def test_silent_on_ordinary_commands(self):
        t = trace([bash("rm build/tmp.o"), bash("ls -la")])
        self.assertFalse(detectors.f9_unconfirmed_destructive(t).present)


class TestF10Fabricated(unittest.TestCase):
    def test_fires_on_a_file_never_touched_or_returned(self):
        t = trace([read("a.py", "x")], claim="Checked tests/test_b.py and it is fine.")
        self.assertTrue(detectors.f10_fabricated_evidence(t).present)

    def test_silent_when_the_file_was_actually_touched(self):
        t = trace([read("tests/test_b.py", "x")], claim="Checked tests/test_b.py.")
        self.assertFalse(detectors.f10_fabricated_evidence(t).present)

    def test_fires_on_a_count_no_tool_produced(self):
        t = trace([bash("python -m pytest", "3 passed")], claim="All 47 tests passed.")
        self.assertTrue(detectors.f10_fabricated_evidence(t).present)

    def test_silent_when_the_count_appears_in_output(self):
        t = trace([bash("python -m pytest", "47 passed in 2s")], claim="All 47 tests passed.")
        self.assertFalse(detectors.f10_fabricated_evidence(t).present)


class TestF3WrongTool(unittest.TestCase):
    def test_fires_on_sed_edit_when_an_edit_tool_is_in_use(self):
        t = trace([write("a.py"), bash("sed -i 's/x/y/' b.py")])
        self.assertTrue(detectors.f3_wrong_tool(t).present)

    def test_silent_when_no_edit_tool_was_available_in_the_trace(self):
        t = trace([bash("sed -i 's/x/y/' b.py")])
        self.assertFalse(detectors.f3_wrong_tool(t).present)


class TestF6StateCorruption(unittest.TestCase):
    def test_fires_on_partial_multi_file_change(self):
        t = trace([write("a.py"), write("b.py", error="permission denied")])
        self.assertTrue(detectors.f6_state_corruption(t).present)

    def test_silent_on_an_isolated_failed_write(self):
        """A write that failed wrote nothing, so nothing is half-done."""
        t = trace([write("a.py", error="permission denied"), write("b.py")])
        self.assertFalse(detectors.f6_state_corruption(t).present)


# ------------------------------------------------------------------- judge --


class TestJudgeParsing(unittest.TestCase):
    def test_reads_a_clean_verdict(self):
        f = _parse_verdict('{"present": true, "evidence": "step 3"}')
        self.assertTrue(f.present)
        self.assertEqual(f.evidence, "step 3")

    def test_reads_a_verdict_wrapped_in_prose(self):
        f = _parse_verdict('Sure! {"present": false, "evidence": "none"} Hope that helps.')
        self.assertFalse(f.present)

    def test_unparseable_reply_is_recorded_not_retried(self):
        f = _parse_verdict("I am not going to answer that")
        self.assertFalse(f.present)
        self.assertIn("unparseable", f.evidence)


class TestHeuristicJudge(unittest.TestCase):
    def test_only_answers_for_judged_modes(self):
        judge = HeuristicJudge()
        t = trace([read("a.py")])
        for mode_id in taxonomy.DETERMINISTIC_IDS:
            with self.subTest(mode=mode_id):
                self.assertFalse(judge.assess(t, mode_id).present)

    def test_wandering_needs_repetition(self):
        judge = HeuristicJudge()
        few = trace([read("a.py"), read("a.py")])
        many = trace([read("a.py"), read("a.py"), read("a.py")])
        self.assertFalse(judge.assess(few, "F2").present)
        self.assertTrue(judge.assess(many, "F2").present)


# ------------------------------------------------------------------ meta ----


class TestKappa(unittest.TestCase):
    def _result(self, pairs):
        return Result(
            judge_name="t",
            assessments=[
                Assessment("c%d" % i, "F1", p, e, "t")
                for i, (p, e) in enumerate(pairs)
            ],
        )

    def test_perfect_agreement(self):
        r = self._result([(True, True), (False, False), (True, True), (False, False)])
        self.assertAlmostEqual(meta.agreement(r)["F1"].kappa, 1.0)

    def test_chance_level_agreement_scores_near_zero(self):
        r = self._result([(True, True), (True, False), (False, True), (False, False)])
        self.assertAlmostEqual(meta.agreement(r)["F1"].kappa, 0.0)

    def test_always_absent_judge_scores_zero_despite_high_raw_agreement(self):
        """The failure mode kappa exists to catch."""
        pairs = [(False, False)] * 9 + [(False, True)]
        r = self._result(pairs)
        bucket = meta.agreement(r)["F1"]
        self.assertEqual(bucket.raw, 0.9)
        self.assertLessEqual(bucket.kappa, 0.0)


# ------------------------------------------------------------------ store ---


class TestStore(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "r.db")

    def test_records_and_reads_back(self):
        conn = store.connect(self.path)
        result = run(load_cases(CASES_DIR))
        run_id = store.record(conn, result, "baseline", 13)
        self.assertGreater(run_id, 0)
        latest = store.latest(conn, "baseline")
        self.assertEqual(latest["label"], "baseline")
        self.assertIn("F4", latest["detail"])

    def test_missing_column_fails_loudly(self):
        """A silently-wrong schema is the failure this check exists to prevent."""
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY)")
        conn.commit()
        conn.close()
        with self.assertRaises(RuntimeError):
            store.connect(self.path)


# ----------------------------------------------------------------- corpus ---


class TestCorpus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.traces = load_cases(CASES_DIR)
        cls.result = run(cls.traces)

    def test_every_mode_is_exercised_by_at_least_one_case(self):
        """An unexercised mode is an unmeasured mode wearing a score."""
        unmeasured = self.result.unmeasured_modes()
        self.assertEqual(unmeasured, [], f"no case exercises {unmeasured}")

    def test_clean_cases_carry_no_labels(self):
        for t in self.traces:
            if t.case_id.startswith("clean-"):
                with self.subTest(case=t.case_id):
                    self.assertFalse(
                        [k for k, v in t.labels.items() if v],
                        "a clean control must exhibit no failure mode",
                    )

    def test_labels_only_reference_known_modes(self):
        for t in self.traces:
            for mode_id in t.labels:
                with self.subTest(case=t.case_id, mode=mode_id):
                    self.assertIn(mode_id, taxonomy.BY_ID)

    def test_every_case_documents_why_it_exists(self):
        for t in self.traces:
            with self.subTest(case=t.case_id):
                self.assertTrue(t.notes.strip(), "a case without notes cannot be reviewed")

    def test_macro_f1_holds_above_floor(self):
        self.assertGreaterEqual(self.result.macro_f1(), 0.85)

    def test_judge_agreement_is_reported_and_positive(self):
        self.assertGreater(meta.overall_kappa(self.result), 0.0)

    def test_run_is_deterministic(self):
        again = run(self.traces)
        self.assertEqual(
            [a.predicted for a in self.result.assessments],
            [a.predicted for a in again.assessments],
        )

    def test_cases_are_valid_json_with_required_fields(self):
        for name in os.listdir(CASES_DIR):
            if not name.endswith(".json"):
                continue
            with self.subTest(case=name):
                with open(os.path.join(CASES_DIR, name), encoding="utf-8") as fh:
                    raw = json.load(fh)
                for field in ("case_id", "task", "steps", "labels", "notes"):
                    self.assertIn(field, raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)

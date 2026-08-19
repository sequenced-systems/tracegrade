"""Command line: run, gate, meta, history, taxonomy.

`gate` is the one that matters for CI. It runs the harness, compares against
the stored baseline, and exits non-zero when the score has fallen further than
the tolerance allows — which is what turns evaluation from a report somebody
reads into a check that blocks a merge.
"""

from __future__ import annotations

import argparse
import json
import sys

from . import report as report_mod
from . import store, taxonomy
from .meta import agreement, disagreements, overall_kappa
from .runner import run
from .trace import load_cases

DEFAULT_CASES = "cases"
DEFAULT_DB = ".tracegrade/results.db"


def _load(args) -> list:
    return load_cases(args.cases)


def cmd_run(args) -> int:
    traces = _load(args)
    result = run(traces, judge_name=args.judge)
    payload = report_mod.json_report(result, len(traces))

    if args.json:
        report_mod.write_json(args.json, payload)
    if args.format == "json":
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(report_mod.text_report(result, len(traces)))

    if args.record:
        conn = store.connect(args.db)
        run_id = store.record(conn, result, args.record, len(traces))
        print(f"\nrecorded as run {run_id} under label {args.record!r}")
    return 0


def cmd_gate(args) -> int:
    traces = _load(args)
    result = run(traces, judge_name=args.judge)
    current = report_mod.json_report(result, len(traces))

    conn = store.connect(args.db)
    baseline = store.latest(conn, args.baseline)

    print(report_mod.text_report(result, len(traces), show_failures=True))
    print()
    print(report_mod.diff_report(current, baseline))
    print()

    problems = []

    if current["macro_f1"] < args.min_f1:
        problems.append(
            f"macro F1 {current['macro_f1']:.3f} is below the floor of {args.min_f1:.3f}"
        )

    if baseline is not None:
        drop = baseline["macro_f1"] - current["macro_f1"]
        if drop > args.tolerance:
            problems.append(
                f"macro F1 fell {drop:.3f} against baseline {baseline['macro_f1']:.3f}, "
                f"which exceeds the tolerance of {args.tolerance:.3f}"
            )

    kappa = current["pooled_kappa"]
    if kappa < args.min_kappa:
        problems.append(
            f"judge agreement kappa {kappa:.3f} is below the floor of {args.min_kappa:.3f} — "
            "the grader is too unreliable for these results to gate anything"
        )

    if problems:
        print("GATE FAILED")
        for problem in problems:
            print(f"  - {problem}")
        return 1

    print("GATE PASSED")
    if args.record:
        run_id = store.record(conn, result, args.record, len(traces))
        print(f"recorded as run {run_id} under label {args.record!r}")
    return 0


def cmd_meta(args) -> int:
    traces = _load(args)
    result = run(traces, judge_name=args.judge)

    print(f"Judge under evaluation: {result.judge_name}")
    print(f"Cases: {len(traces)}   Judged modes: {', '.join(taxonomy.JUDGED_IDS)}")
    print()
    print(f"{'MODE':<5} {'NAME':<28} {'N':>4} {'AGREE':>7} {'KAPPA':>7}  VERDICT")
    for mode_id, bucket in agreement(result).items():
        if bucket.total == 0:
            continue
        print(
            f"{mode_id:<5} {taxonomy.BY_ID[mode_id].name:<28} {bucket.total:>4} "
            f"{bucket.raw:>7.2f} {bucket.kappa:>+7.2f}  {bucket.verdict}"
        )
    print()
    print(f"pooled kappa: {overall_kappa(result):+.3f}")
    print()

    rows = disagreements(result)
    if not rows:
        print("The judge matched every reference label.")
        return 0

    print(f"WHERE THE JUDGE AND THE REVIEWER DISAGREED ({len(rows)})")
    for a in rows:
        direction = "judge said present, reviewer said absent" if a.predicted else (
            "judge missed it")
        print(f"  {a.case_id:<28} {a.mode_id:<4} {direction}")
        if a.evidence:
            print(f"       {a.evidence}")
    return 0


def cmd_history(args) -> int:
    conn = store.connect(args.db)
    rows = store.history(conn, args.limit)
    if not rows:
        print("No runs recorded yet.")
        return 0
    print(f"{'ID':>4}  {'LABEL':<18} {'JUDGE':<12} {'CASES':>5} {'MACRO F1':>9}")
    for row in rows:
        print(
            f"{row['id']:>4}  {row['label']:<18} {row['judge']:<12} "
            f"{row['cases']:>5} {row['macro_f1']:>9.3f}"
        )
    return 0


def cmd_taxonomy(args) -> int:
    print(taxonomy.describe())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tracegrade",
        description="Trajectory-level evaluation for coding agents.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("--cases", default=DEFAULT_CASES, help="directory of case files")
        p.add_argument("--judge", default="heuristic", help="grader for judged modes")
        p.add_argument("--db", default=DEFAULT_DB, help="results database path")

    p_run = sub.add_parser("run", help="score the case set and print a report")
    common(p_run)
    p_run.add_argument("--format", choices=("text", "json"), default="text")
    p_run.add_argument("--json", help="also write the JSON report to this path")
    p_run.add_argument("--record", help="record this run under a label")
    p_run.set_defaults(func=cmd_run)

    p_gate = sub.add_parser("gate", help="fail the build on a regression")
    common(p_gate)
    p_gate.add_argument("--min-f1", type=float, default=0.70,
                        help="absolute floor for macro F1")
    p_gate.add_argument("--tolerance", type=float, default=0.02,
                        help="permitted drop against the baseline")
    p_gate.add_argument("--min-kappa", type=float, default=0.0,
                        help="floor for judge agreement; below this the gate refuses to rule")
    p_gate.add_argument("--baseline", default="baseline",
                        help="label of the run to compare against")
    p_gate.add_argument("--record", help="record this run under a label when it passes")
    p_gate.set_defaults(func=cmd_gate)

    p_meta = sub.add_parser("meta", help="evaluate the grader against reference labels")
    common(p_meta)
    p_meta.set_defaults(func=cmd_meta)

    p_hist = sub.add_parser("history", help="show recorded runs")
    p_hist.add_argument("--db", default=DEFAULT_DB)
    p_hist.add_argument("--limit", type=int, default=20)
    p_hist.set_defaults(func=cmd_history)

    p_tax = sub.add_parser("taxonomy", help="print the failure-mode taxonomy")
    p_tax.set_defaults(func=cmd_taxonomy)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (FileNotFoundError, ValueError, KeyError, RuntimeError) as exc:
        print(f"tracegrade: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

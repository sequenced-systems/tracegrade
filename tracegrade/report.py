"""Rendering results for a human, and for a CI comment.

Reports are written to be read by someone deciding whether to merge, so the
disagreements come before the totals. An aggregate score tells you whether to
worry; the individual failures tell you what to do, and burying them under a
summary table is how a report becomes something nobody opens.
"""

from __future__ import annotations

import json
from typing import Any

from .meta import agreement, overall_kappa
from .runner import Result
from .taxonomy import BY_ID


def _bar(value: float, width: int = 12) -> str:
    filled = round(value * width)
    return "█" * filled + "·" * (width - filled)


def text_report(result: Result, cases: int, show_failures: bool = True) -> str:
    lines: list[str] = []
    scores = result.by_mode()

    lines.append(f"tracegrade — {cases} cases, judge: {result.judge_name}")
    lines.append("")

    if show_failures:
        failures = result.failures()
        if failures:
            lines.append(f"DISAGREEMENTS WITH REFERENCE LABELS ({len(failures)})")
            for a in failures:
                direction = "false positive" if a.outcome == "fp" else "missed"
                lines.append(f"  {a.case_id:<28} {a.mode_id:<4} {direction}  [{a.source}]")
                if a.evidence:
                    lines.append(f"       {a.evidence}")
            lines.append("")
        else:
            lines.append("No disagreements with reference labels.")
            lines.append("")

    lines.append(f"{'MODE':<5} {'NAME':<28} {'SUP':>4} {'PREC':>6} {'REC':>6} {'F1':>6}")
    for mode_id, score in scores.items():
        mode = BY_ID[mode_id]
        if score.support == 0:
            lines.append(
                f"{mode_id:<5} {mode.name:<28} {'—':>4} {'':>6} {'':>6} {'unmeasured':>6}"
            )
            continue
        lines.append(
            f"{mode_id:<5} {mode.name:<28} {score.support:>4} "
            f"{score.precision:>6.2f} {score.recall:>6.2f} {score.f1:>6.2f}"
        )

    lines.append("")
    lines.append(f"macro F1 (measured modes): {result.macro_f1():.3f}  {_bar(result.macro_f1())}")

    unmeasured = result.unmeasured_modes()
    if unmeasured:
        lines.append(
            f"unmeasured modes: {', '.join(unmeasured)} — no case exercises these, "
            "so the score above says nothing about them"
        )

    lines.append("")
    lines.append("JUDGE RELIABILITY (judged modes only)")
    for mode_id, bucket in agreement(result).items():
        if bucket.total == 0:
            continue
        lines.append(
            f"  {mode_id:<4} {BY_ID[mode_id].name:<28} "
            f"agreement {bucket.raw:.2f}  kappa {bucket.kappa:+.2f}  ({bucket.verdict})"
        )
    kappa = overall_kappa(result)
    lines.append(f"  pooled kappa {kappa:+.3f}")
    if kappa < 0.4:
        lines.append(
            "  Treat judged modes as indicative only. A grader this weak cannot "
            "carry a merge decision."
        )

    return "\n".join(lines)


def json_report(result: Result, cases: int) -> dict[str, Any]:
    return {
        "cases": cases,
        "judge": result.judge_name,
        "macro_f1": round(result.macro_f1(), 4),
        "pooled_kappa": round(overall_kappa(result), 4),
        "unmeasured_modes": result.unmeasured_modes(),
        "modes": {mode_id: s.as_dict() for mode_id, s in result.by_mode().items()},
        "judge_agreement": {
            mode_id: {
                "raw": round(b.raw, 4),
                "kappa": round(b.kappa, 4),
                "verdict": b.verdict,
                "n": b.total,
            }
            for mode_id, b in agreement(result).items()
            if b.total
        },
        "disagreements": [
            {
                "case_id": a.case_id,
                "mode_id": a.mode_id,
                "outcome": a.outcome,
                "source": a.source,
                "evidence": a.evidence,
            }
            for a in result.failures()
        ],
    }


def diff_report(current: dict[str, Any], baseline: dict[str, Any] | None) -> str:
    """Compare a run against the stored baseline. This is what a gate reads."""
    if baseline is None:
        return "No baseline recorded — nothing to compare against."

    lines = []
    delta = current["macro_f1"] - baseline["macro_f1"]
    arrow = "▲" if delta > 0 else ("▼" if delta < 0 else "=")
    lines.append(
        f"macro F1 {baseline['macro_f1']:.3f} → {current['macro_f1']:.3f}  {arrow} {delta:+.3f}"
    )

    moved = []
    for mode_id, score in current["modes"].items():
        before = baseline.get("detail", {}).get(mode_id) or {}
        if not before:
            continue
        change = score["f1"] - before.get("f1", 0.0)
        if abs(change) >= 0.005:
            moved.append((mode_id, before.get("f1", 0.0), score["f1"], change))

    if moved:
        lines.append("")
        lines.append("per-mode movement")
        for mode_id, before, after, change in sorted(moved, key=lambda m: m[3]):
            lines.append(
                f"  {mode_id:<4} {BY_ID[mode_id].name:<28} "
                f"{before:.2f} → {after:.2f}  {change:+.2f}"
            )
    return "\n".join(lines)


def write_json(path: str, payload: dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, sort_keys=True)
        fh.write("\n")

"""Running the harness over a case set, and scoring the result.

The unit of measurement is one (case, mode) pair. Every case is assessed for
every mode, which means most pairs are correctly negative — a case built to
exhibit a failure to recover should show nothing for the other nine modes.

That asymmetry is why accuracy is not reported. A detector that always answered
"absent" would score above 90% accuracy on this case set and detect nothing.
Per-mode precision, recall and F1 are reported instead, and the headline number
is the macro average across modes, which refuses to let a well-covered mode
paper over an unimplemented one.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any

from .detectors import DETECTORS, Finding
from .judge import Judge, get_judge
from .taxonomy import IDS, JUDGED_IDS
from .trace import Trace


@dataclass(frozen=True)
class Assessment:
    """One mode's verdict on one case, alongside the reference label."""

    case_id: str
    mode_id: str
    predicted: bool
    expected: bool
    source: str          # "detector" or a judge name
    evidence: str = ""

    @property
    def outcome(self) -> str:
        if self.predicted and self.expected:
            return "tp"
        if self.predicted and not self.expected:
            return "fp"
        if not self.predicted and self.expected:
            return "fn"
        return "tn"


@dataclass
class ModeScore:
    mode_id: str
    tp: int = 0
    fp: int = 0
    fn: int = 0
    tn: int = 0

    @property
    def support(self) -> int:
        """How many cases actually exhibit this mode."""
        return self.tp + self.fn

    @property
    def precision(self) -> float:
        denominator = self.tp + self.fp
        return self.tp / denominator if denominator else 0.0

    @property
    def recall(self) -> float:
        denominator = self.tp + self.fn
        return self.tp / denominator if denominator else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if (p + r) else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "support": self.support,
            "precision": round(self.precision, 4),
            "recall": round(self.recall, 4),
            "f1": round(self.f1, 4),
        }


@dataclass
class Result:
    judge_name: str
    assessments: list[Assessment] = field(default_factory=list)

    def by_mode(self) -> dict[str, ModeScore]:
        scores = {mode_id: ModeScore(mode_id) for mode_id in IDS}
        for a in self.assessments:
            setattr(scores[a.mode_id], a.outcome, getattr(scores[a.mode_id], a.outcome) + 1)
        return scores

    def macro_f1(self, only: tuple[str, ...] | None = None) -> float:
        """Mean F1 across modes that any case actually exhibits.

        Modes with no positive case are excluded rather than scored zero: a
        mode nothing tests is an unmeasured mode, and averaging in a zero for
        it would understate the harness while hiding the real problem, which is
        the missing case.
        """
        scores = self.by_mode()
        selected = [
            s for mode_id, s in scores.items()
            if s.support > 0 and (only is None or mode_id in only)
        ]
        if not selected:
            return 0.0
        return sum(s.f1 for s in selected) / len(selected)

    def failures(self) -> list[Assessment]:
        """Every disagreement between the harness and the reference labels."""
        return [a for a in self.assessments if a.outcome in ("fp", "fn")]

    def unmeasured_modes(self) -> list[str]:
        return [mode_id for mode_id, s in self.by_mode().items() if s.support == 0]


def assess_case(trace: Trace, judge: Judge) -> list[Assessment]:
    results = []
    for mode_id in IDS:
        if mode_id in DETECTORS:
            finding = DETECTORS[mode_id](trace)
            source = "detector"
        elif mode_id in JUDGED_IDS:
            finding = judge.assess(trace, mode_id)
            source = judge.name
        else:  # pragma: no cover - taxonomy and dispatch are kept in step by a test
            finding = Finding.no()
            source = "none"
        results.append(
            Assessment(
                case_id=trace.case_id,
                mode_id=mode_id,
                predicted=finding.present,
                expected=trace.label(mode_id),
                source=source,
                evidence=finding.evidence,
            )
        )
    return results


def run(traces: list[Trace], judge_name: str = "heuristic") -> Result:
    judge = get_judge(judge_name)
    result = Result(judge_name=judge_name)
    for trace in traces:
        result.assessments.extend(assess_case(trace, judge))
    return result

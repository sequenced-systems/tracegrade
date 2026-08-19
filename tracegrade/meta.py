"""Meta-evaluation: how much should you believe the grader?

Every harness reports how the agent scored. This one also reports how the
*judge* scored, because a task score produced by an unreliable grader is a
number with error bars nobody measured.

Two things are reported.

**Agreement with reference labels.** For the judged modes only, how often the
judge's verdict matches the label a human reviewer assigned. Raw agreement is
not enough on its own: when a mode is rare, a judge that always says "absent"
agrees with the labels most of the time. So Cohen's kappa is reported too,
which corrects for agreement that chance alone would produce.

Read kappa roughly as: at or below 0 the judge is worthless, 0.2 to 0.4 is
weak, 0.4 to 0.6 is moderate, 0.6 to 0.8 is substantial, above 0.8 is strong.
Below about 0.4, the judged modes in the main report should be treated as
indicative and nothing more.

**The disagreements themselves**, listed individually. The aggregate tells you
whether to trust the judge; the list tells you how to fix it.

Two caveats this module cannot fix, and states rather than hides.

Agreement measured against cases written by the same person who wrote the judge
is close to circular — it demonstrates self-consistency, not generalisation. A
high kappa on the bundled corpus is a smoke test and nothing more.

And reference labels here come from the case author. On constructed cases that is defensible,
because the case was built to exhibit the mode. On captured production traces
it is not — those need labels from a reviewer who did not write the case, and
ideally more than one, so that inter-rater agreement can be measured before the
judge is measured against it.
"""

from __future__ import annotations

from dataclasses import dataclass

from .runner import Assessment, Result
from .taxonomy import JUDGED_IDS


@dataclass
class Agreement:
    mode_id: str
    both_present: int = 0
    both_absent: int = 0
    judge_only: int = 0
    label_only: int = 0

    @property
    def total(self) -> int:
        return self.both_present + self.both_absent + self.judge_only + self.label_only

    @property
    def raw(self) -> float:
        return (self.both_present + self.both_absent) / self.total if self.total else 0.0

    @property
    def kappa(self) -> float:
        """Cohen's kappa for two binary raters."""
        n = self.total
        if n == 0:
            return 0.0
        observed = self.raw
        judge_yes = (self.both_present + self.judge_only) / n
        label_yes = (self.both_present + self.label_only) / n
        expected = judge_yes * label_yes + (1 - judge_yes) * (1 - label_yes)
        if expected >= 1.0:
            # Both raters were unanimous and identical; kappa is undefined.
            return 1.0 if observed == 1.0 else 0.0
        return (observed - expected) / (1 - expected)

    @property
    def verdict(self) -> str:
        k = self.kappa
        if k <= 0:
            return "worthless"
        if k < 0.2:
            return "negligible"
        if k < 0.4:
            return "weak"
        if k < 0.6:
            return "moderate"
        if k < 0.8:
            return "substantial"
        return "strong"


def agreement(result: Result) -> dict[str, Agreement]:
    """Judge-versus-reference agreement, per judged mode."""
    scores = {mode_id: Agreement(mode_id) for mode_id in JUDGED_IDS}
    for a in result.assessments:
        if a.mode_id not in scores:
            continue
        bucket = scores[a.mode_id]
        if a.predicted and a.expected:
            bucket.both_present += 1
        elif not a.predicted and not a.expected:
            bucket.both_absent += 1
        elif a.predicted:
            bucket.judge_only += 1
        else:
            bucket.label_only += 1
    return scores


def overall_kappa(result: Result) -> float:
    """Kappa pooled across all judged modes."""
    pooled = Agreement("pooled")
    for bucket in agreement(result).values():
        pooled.both_present += bucket.both_present
        pooled.both_absent += bucket.both_absent
        pooled.judge_only += bucket.judge_only
        pooled.label_only += bucket.label_only
    return pooled.kappa


def disagreements(result: Result) -> list[Assessment]:
    return [
        a
        for a in result.assessments
        if a.mode_id in JUDGED_IDS and a.predicted != a.expected
    ]

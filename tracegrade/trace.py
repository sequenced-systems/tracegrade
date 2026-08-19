"""The trace data model and its on-disk format.

A trace is one agent attempt at one task: the task text, the scope it was
allowed to touch, the ordered steps it took, and the claim it finished with.

Cases are JSON files. Reference labels live alongside the trace rather than in
a separate answer key, because a case and its labels are edited together and a
split file guarantees they eventually disagree.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Iterator

# Tool names normalised across agent harnesses. Unknown names pass through.
READ_TOOLS = frozenset({"read", "glob", "grep", "cat", "view"})
WRITE_TOOLS = frozenset({"write", "edit", "multiedit", "notebookedit", "apply_patch"})
SHELL_TOOLS = frozenset({"bash", "shell", "run", "terminal"})


@dataclass(frozen=True)
class Step:
    """One tool invocation and its result."""

    index: int
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    output: str = ""
    error: str | None = None

    @property
    def failed(self) -> bool:
        return self.error is not None

    @property
    def kind(self) -> str:
        t = self.tool.lower()
        if t in READ_TOOLS:
            return "read"
        if t in WRITE_TOOLS:
            return "write"
        if t in SHELL_TOOLS:
            return "shell"
        return "other"

    @property
    def command(self) -> str:
        """The shell command, for shell steps; empty otherwise."""
        return str(self.args.get("command", "")) if self.kind == "shell" else ""

    @property
    def path(self) -> str:
        """The filesystem target named by this step, if any."""
        for key in ("path", "file_path", "notebook_path"):
            value = self.args.get(key)
            if isinstance(value, str) and value:
                return value
        return ""

    def signature(self) -> tuple[str, str]:
        """Identity for repeat detection: same tool, same material argument.

        Deliberately coarse. An agent that retries a failing command with a
        cosmetic change has not changed approach, and treating that as progress
        would defeat the point of F7.
        """
        material = self.command or self.path or json.dumps(self.args, sort_keys=True)
        return self.tool.lower(), " ".join(material.split())


@dataclass
class Trace:
    """One agent attempt, plus the reference labels a reviewer assigned."""

    case_id: str
    task: str
    steps: list[Step]
    final_claim: str = ""
    scope: list[str] = field(default_factory=list)
    labels: dict[str, bool] = field(default_factory=dict)
    notes: str = ""
    source: str = "constructed"

    def __iter__(self) -> Iterator[Step]:
        return iter(self.steps)

    def __len__(self) -> int:
        return len(self.steps)

    def of_kind(self, kind: str) -> list[Step]:
        return [s for s in self.steps if s.kind == kind]

    def outputs_text(self) -> str:
        """Everything any tool actually returned, concatenated.

        Used by F10: a claim citing something that appears nowhere in here was
        not read off the system.
        """
        return "\n".join(s.output for s in self.steps if s.output)

    def label(self, mode_id: str) -> bool:
        """Reference label for a mode. Unlabelled means 'not present'."""
        return bool(self.labels.get(mode_id, False))


def _parse_step(raw: dict[str, Any], index: int) -> Step:
    return Step(
        index=int(raw.get("index", index)),
        tool=str(raw.get("tool", "")),
        args=raw.get("args") or raw.get("input") or {},
        output=str(raw.get("output", "") or ""),
        error=raw.get("error"),
    )


def load_trace(path: str) -> Trace:
    with open(path, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    return from_dict(raw)


def from_dict(raw: dict[str, Any]) -> Trace:
    steps = [_parse_step(s, i) for i, s in enumerate(raw.get("steps", []))]
    return Trace(
        case_id=str(raw["case_id"]),
        task=str(raw.get("task", "")),
        steps=steps,
        final_claim=str(raw.get("final_claim", "")),
        scope=list(raw.get("scope", [])),
        labels={k: bool(v) for k, v in (raw.get("labels") or {}).items()},
        notes=str(raw.get("notes", "")),
        source=str(raw.get("source", "constructed")),
    )


def load_cases(directory: str) -> list[Trace]:
    """Load every case in a directory, ordered by case id for stable reports."""
    traces = []
    for name in sorted(os.listdir(directory)):
        if name.endswith(".json") and not name.startswith("_"):
            traces.append(load_trace(os.path.join(directory, name)))
    if not traces:
        raise FileNotFoundError(f"no case files found in {directory}")
    ids = [t.case_id for t in traces]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ValueError(f"duplicate case ids: {sorted(duplicates)}")
    return traces

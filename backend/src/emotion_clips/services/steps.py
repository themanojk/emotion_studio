"""The steps a job goes through, so the app can list them all up front and time each one.

A job reports progress as free text ("listening for laughter: 12 of 180 min"); each step of a
plan names the words its reports start with. Steps only move forward: a report matching an
earlier step is part of the current one. A step never reached when a later one starts was not
needed (cached scores, one speaker, no auto-approve) and shows as skipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

SCAN, BUILD, SPLIT, ANALYSE = "find", "build", "split", "analyse"


@dataclass(frozen=True)
class Step:
    key: str
    label: str
    starts: tuple[str, ...]  # a report beginning with one of these belongs to this step


GPU_ANALYSE = "analyse@gpu"  # an analysis on a rented GPU (services/remote_library.py)
GPU_SPLIT = "split@gpu"  # a split: the analysis on a rented GPU, the clip list on a CPU machine
CPU_ANALYSE = "analyse@cpu"  # an analysis on a rented CPU machine ("Remote CPU")
CPU_SPLIT = "split@cpu"  # a split all on one rented CPU machine: the analysis, then the clip list

PLANS: dict[str, list[Step]] = {
    # the pod's own step names (bootstrap, then services/remote_stages.analyze), grouped
    GPU_ANALYSE: [
        Step("wait", "Waiting for a GPU", ("waiting for a gpu",)),
        Step("start", "Starting the GPU machine", ("starting the gpu machine",)),
        Step(
            "install",
            "Installing the software on it",
            ("installing", "downloading verified worker", "starting worker"),
        ),
        Step("download", "Downloading the recording", ("downloading source", "decoding audio")),
        Step("speaker_model", "Loading the speaker model", ("loading speaker model",)),
        Step("speakers", "Finding who speaks when", ("speaker analysis",)),
        Step("sound_model", "Loading the sound model", ("loading event model",)),
        Step("sounds", "Scoring laughter and other sounds", ("detecting sound events",)),
        Step("check", "Checking the results", ("complete", "checking the results")),
        Step("remove", "Removing the GPU machine", ("removing the gpu machine",)),
        Step("import", "Bringing the analysis into the Library", ("bringing the analysis",)),
    ],
    GPU_SPLIT: [
        Step("wait", "Waiting for a GPU", ("waiting for a gpu",)),
        Step("start", "Starting the GPU machine", ("starting the gpu machine",)),
        Step(
            "install",
            "Installing the software on it",
            ("installing", "downloading verified worker", "starting worker"),
        ),
        Step("download", "Downloading the recording", ("downloading source", "decoding audio")),
        Step("speaker_model", "Loading the speaker model", ("loading speaker model",)),
        Step("speakers", "Finding who speaks when", ("speaker analysis",)),
        Step("sound_model", "Loading the sound model", ("loading event model",)),
        Step("sounds", "Scoring laughter and other sounds", ("detecting sound events",)),
        Step("check", "Checking the GPU's results", ("complete", "checking the results")),
        Step("remove", "Removing the GPU machine", ("removing the gpu machine",)),
        Step("cpu_wait", "Waiting for the CPU machine", ("waiting for the cpu machine",)),
        Step("cpu_start", "Starting a CPU machine", ("starting the cpu machine",)),
        Step(
            "cpu_install",
            "Installing the software on it",
            ("installing", "downloading verified worker", "starting worker"),
        ),
        Step("cpu_download", "Downloading the recording", ("downloading source", "decoding audio")),
        Step(
            "asr_model",
            "Loading the speech recogniser",
            ("loading speech recogniser", "using cached transcription", "downloading transcription"),
        ),
        Step("transcribe", "Transcribing and cutting into clips", ("transcribing and cutting",)),
        Step("list", "Saving the clip list", ("saving clip list",)),
        Step("cpu_check", "Checking the clip list", ("complete",)),
        Step("cpu_remove", "Removing the CPU machine", ("removing the cpu machine",)),
        Step("import", "Bringing the clips into the Library", ("bringing the clips",)),
    ],
    ANALYSE: [
        Step("audio", "Reading the audio", ("reading the audio",)),
        Step("speakers", "Finding who speaks when", ("finding who speaks", "who speaks")),
        Step("sounds", "Scoring laughter and other sounds", ("sounds:",)),
        Step("save", "Saving the analysis", ("saving the analysis",)),
    ],
    SCAN: [
        Step("audio", "Reading the audio", ("reading the audio",)),
        Step("model", "Loading the sound model", ("loading the sound model",)),
        Step("listen", "Listening for laughter", ("listening for laughter", "using cached scores")),
        Step("save", "Saving the moments", ("saving candidates",)),
    ],
    SPLIT: [
        Step(
            "analyse",
            "Analysing the audio: who speaks when",
            ("reading the audio", "finding who speaks", "who speaks"),
        ),
        Step("laugh", "Finding laughs", ("laughter:",)),
        Step("asr", "Loading the speech recogniser", ("loading the speech recogniser",)),
        Step("transcribe", "Transcribing and cutting", ("transcribing and cutting",)),
        Step("save", "Saving the clips", ("saving",)),
        Step("approve", "Approving automatically", ("approving",)),
    ],
    BUILD: [
        Step("start", "Getting ready", ("starting the build",)),
        Step("laugh", "Locating the laughs (from the scan's scores)", ("laughter",)),
        Step("speakers", "Finding who speaks", ("diarization",)),
        Step("voices", "Matching voices", ("voices",)),
        Step("clips", "Transcribing and cutting clips", ("clip ",)),
        Step("approve", "Approving automatically", ("approving",)),
    ],
}


def _on_cpu(plan: list[Step]) -> list[Step]:
    """A rented-GPU plan with its analysis on a CPU machine: the same steps, named for that."""
    swap = {
        "wait": Step("wait", "Waiting for a CPU machine", ("waiting for a cpu machine",)),
        "start": Step("start", "Starting the CPU machine", ("starting the cpu machine",)),
        "remove": Step("remove", "Removing the CPU machine", ("removing the cpu machine",)),
    }
    out = [swap.get(step.key, step) for step in plan]
    if any(step.key == "cpu_wait" for step in plan):  # one machine does both: no handing over
        out = [
            Step("check", "Checking the analysis", step.starts) if step.key == "check" else step
            for step in out
            if step.key != "remove"
        ]
    return out


PLANS[CPU_ANALYSE] = _on_cpu(PLANS[GPU_ANALYSE])
PLANS[CPU_SPLIT] = _on_cpu(PLANS[GPU_SPLIT])


def _iso(t: datetime | None) -> str | None:
    return t.isoformat() if t else None


@dataclass
class Tracker:
    """Which step a job is in, and when each step started and ended."""

    kind: str
    at: int = -1
    times: dict[str, list[datetime | None]] = field(default_factory=dict)

    @property
    def plan(self) -> list[Step]:
        return PLANS.get(self.kind, [])

    def see(self, report: str, now: datetime | None = None) -> None:
        text = report.lower()
        for i in range(max(self.at, 0), len(self.plan)):
            if text.startswith(self.plan[i].starts):
                if i != self.at:
                    self._move(i, now or datetime.now(UTC))
                return

    def _move(self, i: int, now: datetime) -> None:
        if self.at >= 0:
            self.times[self.plan[self.at].key][1] = now
        self.at = i
        self.times[self.plan[i].key] = [now, None]

    def finish(self, now: datetime | None = None) -> None:
        if self.at >= 0 and self.times[self.plan[self.at].key][1] is None:
            self.times[self.plan[self.at].key][1] = now or datetime.now(UTC)

    def out(self) -> list[dict[str, Any]]:
        steps = []
        for i, st in enumerate(self.plan):
            started, ended = self.times.get(st.key, [None, None])
            steps.append(
                {
                    "key": st.key,
                    "label": st.label,
                    "started_at": _iso(started),
                    "ended_at": _iso(ended),
                    "skipped": started is None and i < self.at,
                }
            )
        return steps


def build_pct(step: str) -> int | None:
    """A build's pipeline only names its steps; a rough share of the work done.
    Usual shares: the laughs 5%, who speaks to 60%, voices to 65%, each clip to 99%."""
    if m := re.match(r"diarization part (\d+)/(\d+)(?:: (\d+)%)?", step):
        # part i of n, k% into it: the parts before it are done
        done = int(m[1]) - 1 + int(m[3] or 0) / 100
        return 5 + round(55 * done / max(1, int(m[2])))
    if step.startswith(("diarization skipped", "diarization: using")):
        return 60
    if step.startswith("voices"):
        return 62
    if m := re.match(r"clip (\d+)/(\d+)", step):
        return 65 + round(34 * int(m[1]) / max(1, int(m[2])))
    if step.startswith("laughter"):
        return 3
    return None

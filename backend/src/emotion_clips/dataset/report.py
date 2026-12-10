"""Dataset numbers, counted the way the collection rules ask (section 8):

- raw source hours, candidate hours (current, not rejected clips), approved hours and
  unknown/unreviewed hours are reported separately;
- time per delivery label is the union of reviewed intervals, so overlapping clips are never
  counted twice; and it is split by speaker and by language;
- detector scores are never counted as emotion duration.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..db.models import DELIVERY_LABELS, Clip, Moment, Project, Source
from ..db.repo import get_tenant
from .intervals import Interval, subtract, total


def _h(seconds: float) -> float:
    return round(seconds / 3600, 4)


def summary(s: Session, project: str | None = None, tenant: str | None = None) -> dict[str, Any]:
    t = get_tenant(s, tenant)
    srcq = select(Source).join(Project).where(Project.tenant_id == t.id)
    if project:
        srcq = srcq.where(Project.name == project)
    sources = list(s.scalars(srcq.order_by(Source.id)))
    ids = [x.id for x in sources]
    clips = (
        list(
            s.scalars(
                select(Clip)
                .where(Clip.source_id.in_(ids), Clip.is_current)
                .options(selectinload(Clip.spans), selectinload(Clip.speaker))
            )
        )
        if ids
        else []
    )

    status_counts: dict[str, int] = defaultdict(int)
    candidate: dict[int, list[Interval]] = defaultdict(list)
    approved: dict[int, list[Interval]] = defaultdict(list)
    reviewed: dict[int, list[Interval]] = defaultdict(list)
    # label -> source -> intervals; label -> speaker -> ...; label -> language -> ...
    by_label: dict[str, dict[int, list[Interval]]] = defaultdict(lambda: defaultdict(list))
    by_label_approved: dict[str, dict[int, list[Interval]]] = defaultdict(lambda: defaultdict(list))
    by_speaker: dict[tuple[str, str], dict[int, list[Interval]]] = defaultdict(lambda: defaultdict(list))
    by_language: dict[tuple[str, str], dict[int, list[Interval]]] = defaultdict(lambda: defaultdict(list))
    eligible_iv: dict[int, list[Interval]] = defaultdict(list)
    eligible = 0
    for c in clips:
        status_counts[c.review_status] += 1
        if c.review_status == "rejected":
            continue
        span_abs = (c.start_s, c.end_s)
        candidate[c.source_id].append(span_abs)
        if c.review_status == "approved":
            approved[c.source_id].append(span_abs)
        if c.training_eligible:
            eligible += 1
            eligible_iv[c.source_id].append(span_abs)
        speaker = c.speaker.key if c.speaker and c.speaker_status == "confirmed" else "unassigned"
        lang = "+".join(c.language_verified) if c.language_verified else "unverified"
        for sp in c.spans:
            iv = (c.start_s + sp.start_s, c.start_s + sp.end_s)
            reviewed[c.source_id].append(iv)
            by_label[sp.label][c.source_id].append(iv)
            by_speaker[(sp.label, speaker)][c.source_id].append(iv)
            by_language[(sp.label, lang)][c.source_id].append(iv)
            if c.review_status == "approved":
                by_label_approved[sp.label][c.source_id].append(iv)

    def hours(per_source: dict[int, list[Interval]]) -> float:
        return _h(sum(total(v) for v in per_source.values()))

    unknown = sum(total(subtract(candidate[sid], reviewed[sid])) for sid in candidate)
    labels = {
        lab: {"reviewed_hours": hours(by_label[lab]), "approved_hours": hours(by_label_approved[lab])}
        for lab in DELIVERY_LABELS
    }
    speakers: dict[str, dict[str, float]] = defaultdict(dict)
    for (lab, spk), v in sorted(by_speaker.items()):
        speakers[spk][lab] = hours(v)
    languages: dict[str, dict[str, float]] = defaultdict(dict)
    for (lab, lang), v in sorted(by_language.items()):
        languages[lang][lab] = hours(v)

    mq = select(Moment.decision, Moment.id).where(Moment.source_id.in_(ids)) if ids else None
    moments: dict[str, int] = defaultdict(int)
    if mq is not None:
        for decision, _ in s.execute(mq):
            moments[decision] += 1
    return {
        "sources": len(sources),
        "raw_source_hours": _h(sum(x.duration_s or 0 for x in sources)),
        "sources_without_duration": sum(1 for x in sources if x.duration_s is None),
        "clips": len(clips),
        "clips_by_review_status": dict(sorted(status_counts.items())),
        "candidate_hours": hours(candidate),
        "approved_hours": hours(approved),
        "unreviewed_hours": _h(unknown),
        "training_eligible_clips": eligible,
        "training_eligible_hours": hours(eligible_iv),
        "labels": labels,
        "by_speaker": dict(speakers),
        "by_language": dict(languages),
        "machine_moments": dict(sorted(moments.items())),
    }

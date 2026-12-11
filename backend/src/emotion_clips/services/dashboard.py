"""The dashboard's working view of a project: per recording and speaker progress, the emotion
found, who reviewed what, review activity per day, recent jobs and spot checks. Every number is
an aggregate in the database (a handful of queries, not one per clip)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import Date, case, cast, distinct, func, select
from sqlalchemy.orm import Session

from ..dataset.auto import AUTO_HANDLE, spot_check_tally
from ..db.models import APPROVED, Clip, ClipRevision, DeliverySpan, Run, Source, Speaker, Tenant, User
from ..db.repo import get_project

EMOTIONAL = ("speaker_smiling", "speaker_laughing_words", "standalone_laughter")
ACTIVITY_DAYS = 14


def overview(s: Session, tenant: Tenant, project: str | None = None) -> dict[str, Any]:
    proj = get_project(s, project or "default", tenant.slug)
    current = (Clip.is_current.is_(True), Source.project_id == proj.id)

    # clips per recording: how far review has got, and how much is training-ready
    per_source = {
        r.source_id: r
        for r in s.execute(
            select(
                Clip.source_id,
                func.count(Clip.id).label("clips"),
                func.sum(case((Clip.review_status == APPROVED, 1), else_=0)).label("approved"),
                func.sum(case((Clip.review_status == "rejected", 1), else_=0)).label("rejected"),
                func.sum(case((Clip.training_eligible.is_(True), 1), else_=0)).label("eligible"),
                func.sum(Clip.duration_s).label("seconds"),
            )
            .join(Source)
            .where(*current)
            .group_by(Clip.source_id)
        )
    }
    # emotion per recording and label: clips that carry it, and its seconds
    emotion = s.execute(
        select(
            Clip.source_id,
            Clip.speaker_id,
            DeliverySpan.label,
            func.count(distinct(Clip.id)).label("clips"),
            func.sum(DeliverySpan.end_s - DeliverySpan.start_s).label("seconds"),
        )
        .join(Clip, DeliverySpan.clip_id == Clip.id)
        .join(Source)
        .where(*current, DeliverySpan.label.in_(EMOTIONAL))
        .group_by(Clip.source_id, Clip.speaker_id, DeliverySpan.label)
    ).all()

    def emotion_of(**where: int | None) -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        for e in emotion:
            if all(getattr(e, k) == v for k, v in where.items()):
                o = out.setdefault(e.label, {"clips": 0, "seconds": 0.0})
                o["clips"] += e.clips
                o["seconds"] += float(e.seconds or 0)
        return out

    recordings = []
    for src in s.scalars(select(Source).where(Source.project_id == proj.id).order_by(Source.seq.desc())):
        r = per_source.get(src.id)
        recordings.append(
            {
                "id": src.id,
                "seq": src.seq,
                "file_name": src.file_name,
                "hours": (src.duration_s or 0) / 3600,
                "clips": r.clips if r else 0,
                "approved": int(r.approved or 0) if r else 0,
                "rejected": int(r.rejected or 0) if r else 0,
                "eligible": int(r.eligible or 0) if r else 0,
                "clip_hours": float(r.seconds or 0) / 3600 if r else 0.0,
                "emotion": emotion_of(source_id=src.id),
            }
        )

    speakers = []
    for sp_id, name, key, clips, approved in s.execute(
        select(
            Speaker.id,
            Speaker.name,
            Speaker.key,
            func.count(Clip.id),
            func.sum(case((Clip.review_status == APPROVED, 1), else_=0)),
        )
        .join(Clip, Clip.speaker_id == Speaker.id)
        .join(Source, Clip.source_id == Source.id)
        .where(*current, Speaker.merged_into_id.is_(None))
        .group_by(Speaker.id, Speaker.name, Speaker.key)
        .order_by(func.count(Clip.id).desc())
    ):
        speakers.append(
            {
                "id": sp_id,
                "name": name or key,
                "clips": clips,
                "approved": int(approved or 0),
                "emotion": emotion_of(speaker_id=sp_id),
            }
        )

    # who reviewed: approvals they own, labels they set, and when they last changed anything
    approvals = dict(
        s.execute(
            select(Clip.reviewer_id, func.count(Clip.id))
            .join(Source)
            .where(*current, Clip.review_status == APPROVED)
            .group_by(Clip.reviewer_id)
        ).all()
    )
    labels = dict(
        s.execute(
            select(DeliverySpan.reviewer_id, func.count(DeliverySpan.id))
            .join(Clip, DeliverySpan.clip_id == Clip.id)
            .join(Source)
            .where(*current)
            .group_by(DeliverySpan.reviewer_id)
        ).all()
    )
    revised = s.execute(
        select(ClipRevision.changed_by_id, func.count(ClipRevision.id), func.max(ClipRevision.created_at))
        .join(Clip, ClipRevision.clip_id == Clip.id)
        .join(Source)
        .where(Source.project_id == proj.id)
        .group_by(ClipRevision.changed_by_id)
    ).all()
    last = {uid: (n, at) for uid, n, at in revised}
    reviewers: list[dict[str, Any]] = []
    for u in s.scalars(select(User).where(User.tenant_id == tenant.id)):
        n, at = last.get(u.id, (0, None))
        if not (approvals.get(u.id) or labels.get(u.id) or n):
            continue
        reviewers.append(
            {
                "handle": u.handle or "",
                "name": u.name,
                "machine": u.handle == AUTO_HANDLE,
                "approved": approvals.get(u.id, 0),
                "labels": labels.get(u.id, 0),
                "changes": n,
                "last_active": at,
            }
        )
    reviewers.sort(key=lambda r: (bool(r["machine"]), -r["changes"]))

    # changes per day (people and the machine apart), the last two weeks
    since = datetime.now(UTC) - timedelta(days=ACTIVITY_DAYS - 1)
    auto_ids = set(s.scalars(select(User.id).where(User.tenant_id == tenant.id, User.handle == AUTO_HANDLE)))
    day = (  # SQLite has no date type: its date() gives the "YYYY-MM-DD" text
        cast(ClipRevision.created_at, Date)
        if s.get_bind().dialect.name == "postgresql"
        else func.date(ClipRevision.created_at)
    )
    per_day: dict[date, dict[str, int]] = {}
    for d, who, n in s.execute(
        select(day, ClipRevision.changed_by_id, func.count(ClipRevision.id))
        .join(Clip, ClipRevision.clip_id == Clip.id)
        .join(Source)
        .where(Source.project_id == proj.id, ClipRevision.created_at >= since)
        .group_by(day, ClipRevision.changed_by_id)
    ):
        d = d if isinstance(d, date) else date.fromisoformat(str(d)[:10])
        per_day.setdefault(d, {"people": 0, "machine": 0})["machine" if who in auto_ids else "people"] += n
    today = datetime.now(UTC).date()
    activity = [
        {"day": d.isoformat(), **per_day.get(d, {"people": 0, "machine": 0})}
        for d in (today - timedelta(days=i) for i in range(ACTIVITY_DAYS - 1, -1, -1))
    ]

    names = {src["id"]: src["file_name"] for src in recordings}
    runs = [
        {
            "id": r.id,
            "kind": r.kind,
            "status": r.status,
            "recording": names.get(r.source_id or -1),
            "source_id": r.source_id,
            "started_at": r.started_at,
            "minutes": ((r.finished_at - r.started_at).total_seconds() / 60)
            if r.finished_at and r.started_at
            else None,
            "error": (r.error or "")[:300] or None,
        }
        for r in s.scalars(
            select(Run)
            .join(Source, Run.source_id == Source.id)
            .where(Source.project_id == proj.id)
            .order_by(Run.id.desc())
            .limit(8)
        )
    ]
    return {
        "recordings": recordings,
        "speakers": speakers,
        "reviewers": reviewers,
        "activity": activity,
        "runs": runs,
        "spot_checks": spot_check_tally(s, proj.id),
        "emotion": emotion_of(),
    }

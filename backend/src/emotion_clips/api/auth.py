"""The one place a request's team (tenant) and acting user are worked out. Every route goes
through here (a test checks it), so the rules live in one spot: the team is the one named
(default: settings.default_tenant), and the user is the X-User-Handle the app's "Reviewing as"
picker sends, an active member of that team (none: the team's owner). There is no sign-in: what
a user may do is decided by their role, in the services (require_writer, owner or admin)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..db.models import Tenant, User
from ..db.repo import get_tenant
from ..services import clips as clip_svc


def tenant(s: Session, slug: str | None = None) -> Tenant:
    return get_tenant(s, slug)


def user(s: Session, t: Tenant, handle: str | None = None) -> User | None:
    return clip_svc.resolve_user(s, t, handle)

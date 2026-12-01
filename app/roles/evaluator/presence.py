from datetime import datetime, timedelta

from sqlalchemy import select

from app.core.config import get_settings
from app.modules.auth.models.authentication import AuthSession
from app.modules.pricing.services.quote import great_circle_meters
from app.roles.evaluator.models import SearchPresence


def active_searches(at: datetime):
    return select(SearchPresence).join(AuthSession, AuthSession.id == SearchPresence.session_id).where(
        SearchPresence.active.is_(True),
        SearchPresence.last_seen_at > at - timedelta(seconds=get_settings().realtime_lease_seconds),
        AuthSession.user_id == SearchPresence.user_id,
        AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > at,
    )


def in_search_radius(presence: SearchPresence, latitude: float, longitude: float) -> bool:
    return great_circle_meters(
        (presence.latitude, presence.longitude), (latitude, longitude),
    ) <= presence.radius_km * 1000

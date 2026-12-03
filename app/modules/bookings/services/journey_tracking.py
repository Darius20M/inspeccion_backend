from uuid import UUID

import jwt
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import now, secret
from app.modules.auth.models.authentication import AuthSession
from app.modules.auth.repositories.authentication import locked_user
from app.modules.auth.services.authentication import active_session
from app.modules.bookings.schemas.journey import JourneyTrackingToken
from app.modules.bookings.services.journey import SHARING_LEAD, Journey

AUDIENCE = "inspeccion-journey-location"


def issue_tracking_token(journey: Journey, user_id: UUID, session: AuthSession) -> JourneyTrackingToken:
    if not journey.home or not journey.evaluator:
        raise HTTPException(404, detail={"code": "BOOKING_NOT_FOUND"})
    issued = now()
    journey.require_sharing_destination(issued)
    expires = min(journey.record.quote.ends_at + SHARING_LEAD, session.expires_at)
    token = jwt.encode(
        {"sub": str(user_id), "sid": str(session.id), "booking": str(journey.record.booking.id),
         "iss": f"inspeccion:{get_settings().app_env}", "aud": AUDIENCE, "iat": issued, "exp": expires},
        secret("jwt_secret"), algorithm="HS256",
    )
    return JourneyTrackingToken(token=token, expires_at=expires)


async def tracking_evaluator(db: AsyncSession, booking_id: UUID, token: str) -> UUID:
    try:
        if not token or len(token) > 4096:
            raise ValueError
        claims = jwt.decode(
            token, secret("jwt_secret"), algorithms=["HS256"], audience=AUDIENCE,
            issuer=f"inspeccion:{get_settings().app_env}",
            options={"require": ["exp", "iat", "sub", "sid", "booking"]},
        )
        if UUID(claims["booking"]) != booking_id:
            raise ValueError
        user_id, session_id = UUID(claims["sub"]), UUID(claims["sid"])
    except (jwt.InvalidTokenError, ValueError, TypeError, AttributeError):
        raise HTTPException(401, detail={"code": "INVALID_JOURNEY_TRACKING_TOKEN"}) from None
    user = await locked_user(db, user_id)
    session = await db.get(AuthSession, session_id, populate_existing=True)
    if not active_session(session, user):
        raise HTTPException(401, detail={"code": "INVALID_JOURNEY_TRACKING_TOKEN"})
    return user_id

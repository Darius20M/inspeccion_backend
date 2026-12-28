from datetime import timedelta
from secrets import token_urlsafe
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import digest, now
from app.modules.auth.models.authentication import AuthSession
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authentication import active_session
from app.modules.users.models.user import User
from app.roles.evaluator.models import SocketTicket

SocketScope = Literal["evaluator", "customer"]


async def require_socket_session(db: AsyncSession, user_id: UUID, session_id: UUID) -> None:
    user = await db.get(User, user_id, populate_existing=True)
    session = await db.get(AuthSession, session_id, populate_existing=True)
    if not active_session(session, user) or session.user_id != user_id:
        raise HTTPException(401, detail={"code": "INVALID_SESSION"})


async def issue_ticket(db: AsyncSession, user_id: UUID, session_id: UUID, scope: SocketScope) -> dict:
    await limit(db, f"{scope}_ticket_user", str(user_id), get_settings().realtime_ticket_user_limit, 60)
    await db.execute(delete(SocketTicket).where(SocketTicket.expires_at < now()))
    await db.execute(delete(SocketTicket).where(SocketTicket.session_id == session_id, SocketTicket.scope == scope))
    token = token_urlsafe(32)
    db.add(SocketTicket(token_hash=digest(token), user_id=user_id, session_id=session_id, scope=scope,
                        expires_at=now() + timedelta(seconds=30)))
    return {"ticket": token, "expires_in": 30, "path": f"/api/v1/{scope}/realtime"}


async def consume_ticket(db: AsyncSession, token: str, scope: SocketScope) -> tuple[UUID, UUID]:
    if not 30 <= len(token) <= 100:
        raise HTTPException(401, detail={"code": "INVALID_SOCKET_TICKET"})
    record = await db.get(SocketTicket, digest(token), with_for_update=True)
    if not record or record.scope != scope or record.expires_at <= now():
        raise HTTPException(401, detail={"code": "INVALID_SOCKET_TICKET"})
    await require_socket_session(db, record.user_id, record.session_id)
    identity = record.user_id, record.session_id
    await db.delete(record)
    return identity

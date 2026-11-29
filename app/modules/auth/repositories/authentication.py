from datetime import timedelta
from uuid import UUID

from sqlalchemy import case, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthRejected
from app.core.security import fingerprint, now
from app.modules.auth.models.authentication import AuthAuditEvent, AuthChallenge, AuthRateLimit, AuthSession
from app.modules.users.models.user import User


async def user_by_email(db: AsyncSession, email: str, *, lock: bool = False) -> User | None:
    query = select(User).where(User.email == email)
    return await db.scalar(query.with_for_update().execution_options(populate_existing=True) if lock else query)


async def locked_user(db: AsyncSession, user_id: UUID) -> User | None:
    return await db.get(User, user_id, with_for_update=True, populate_existing=True)


async def limit(db: AsyncSession, scope: str, subject: str, quota: int, window: int) -> None:
    timestamp = now()
    reset = timestamp + timedelta(seconds=window)
    stmt = insert(AuthRateLimit).values(
        scope=scope, subject_hash=fingerprint(f"{scope}:{subject}"), window_end=reset, count=1,
    )
    expired = AuthRateLimit.window_end <= timestamp
    stmt = stmt.on_conflict_do_update(
        index_elements=[AuthRateLimit.scope, AuthRateLimit.subject_hash],
        set_={"window_end": case((expired, reset), else_=AuthRateLimit.window_end),
              "count": case((expired, 1), else_=AuthRateLimit.count + 1)},
        where=or_(expired, AuthRateLimit.count < quota),
    ).returning(AuthRateLimit.count)
    if await db.scalar(stmt) is None:
        raise AuthRejected(429, "RATE_LIMITED", headers={"Retry-After": str(window)})


async def clear_limit(db: AsyncSession, scope: str, subject: str) -> None:
    row = await db.get(AuthRateLimit, (scope, fingerprint(f"{scope}:{subject}")))
    if row:
        await db.delete(row)


async def revoke(
    db: AsyncSession, user_id: UUID, *, except_id: UUID | None = None, only_id: UUID | None = None
) -> None:
    filters = [AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None)]
    if except_id is not None:
        filters.append(AuthSession.id != except_id)
    if only_id is not None:
        filters.append(AuthSession.id == only_id)
    await db.execute(update(AuthSession).where(*filters).values(revoked_at=now(), access_hash=None))


async def close_challenges(db: AsyncSession, user_id: UUID, *purposes: str) -> None:
    filters = [AuthChallenge.user_id == user_id, AuthChallenge.consumed_at.is_(None)]
    if purposes:
        filters.append(AuthChallenge.purpose.in_(purposes))
    await db.execute(update(AuthChallenge).where(*filters).values(consumed_at=now(), pending_totp=None, code_hash=None))


def audit(db: AsyncSession, action: str, actor_id: UUID | None, target_id: UUID | None = None) -> None:
    db.add(AuthAuditEvent(action=action, actor_id=actor_id, target_id=target_id, occurred_at=now()))

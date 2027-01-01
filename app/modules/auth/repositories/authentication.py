from datetime import timedelta
from math import ceil
from uuid import UUID

from sqlalchemy import case, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AuthRejected
from app.core.security import fingerprint, now
from app.modules.auth.models.authentication import AuthAuditEvent, AuthChallenge, AuthRateLimit, AuthSession
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.users.models.user import User, UserRole


async def user_by_email(db: AsyncSession, email: str, *, lock: bool = False) -> User | None:
    query = select(User).where(User.email == email)
    return await db.scalar(query.with_for_update().execution_options(populate_existing=True) if lock else query)


async def locked_user(db: AsyncSession, user_id: UUID) -> User | None:
    return await db.get(User, user_id, with_for_update=True, populate_existing=True)


async def is_platform_admin(db: AsyncSession, user_id: UUID) -> bool:
    role = await db.get(UserRole, (user_id, "PLATFORM_ADMIN"))
    return role is not None and role.status == "active"


async def is_approved_evaluator(db: AsyncSession, user_id: UUID) -> bool:
    evaluator = await db.scalar(
        select(UserRole.user_id).join(EvaluatorProfile, EvaluatorProfile.user_id == UserRole.user_id).where(
            UserRole.user_id == user_id, UserRole.role == "EVALUATOR", UserRole.status == "active",
            EvaluatorProfile.status == "approved",
        )
    )
    return evaluator is not None


async def limit(db: AsyncSession, scope: str, subject: str, quota: int, window: int) -> None:
    timestamp = now()
    reset = timestamp + timedelta(seconds=window)
    subject_hash = fingerprint(f"{scope}:{subject}")
    stmt = insert(AuthRateLimit).values(scope=scope, subject_hash=subject_hash, window_end=reset, count=1)
    expired = AuthRateLimit.window_end <= timestamp
    stmt = stmt.on_conflict_do_update(
        index_elements=[AuthRateLimit.scope, AuthRateLimit.subject_hash],
        set_={"window_end": case((expired, reset), else_=AuthRateLimit.window_end),
              "count": case((expired, 1), else_=AuthRateLimit.count + 1)},
        where=or_(expired, AuthRateLimit.count < quota),
    ).returning(AuthRateLimit.count)
    if await db.scalar(stmt) is None:
        until = await db.scalar(select(AuthRateLimit.window_end).where(
            AuthRateLimit.scope == scope, AuthRateLimit.subject_hash == subject_hash,
        ))
        raise rate_limited((until - timestamp).total_seconds() if until else window)


def rate_limited(seconds: float) -> AuthRejected:
    return AuthRejected(429, "RATE_LIMITED", headers={"Retry-After": str(max(1, ceil(seconds)))})


async def login_budget(db: AsyncSession, email: str) -> AuthRateLimit:
    settings = get_settings()
    timestamp = now()
    key = ("login_email", fingerprint(f"login_email:{email}"))
    await db.execute(insert(AuthRateLimit).values(
        scope=key[0], subject_hash=key[1], count=0,
        window_end=timestamp + timedelta(seconds=settings.login_window_seconds),
    ).on_conflict_do_nothing())
    row = await db.get(AuthRateLimit, key, with_for_update=True)
    timestamp = now()
    if row.window_end <= timestamp:
        row.count = 0
        row.blocked_until = None
        row.window_end = timestamp + timedelta(seconds=settings.login_window_seconds)
    if row.blocked_until and row.blocked_until > timestamp:
        raise rate_limited((row.blocked_until - timestamp).total_seconds())
    return row


def record_login_failure(row: AuthRateLimit) -> None:
    settings = get_settings()
    row.count += 1
    if row.count >= settings.login_email_limit:
        steps = min(row.count - settings.login_email_limit, 6)
        wait = min(60, settings.login_backoff_seconds * 2**steps)
        row.blocked_until = min(row.window_end, now() + timedelta(seconds=wait))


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


def audit(
    db: AsyncSession, action: str, actor_id: UUID | None, target_id: UUID | None = None, reason: str | None = None,
) -> None:
    db.add(AuthAuditEvent(action=action, actor_id=actor_id, target_id=target_id, reason=reason, occurred_at=now()))

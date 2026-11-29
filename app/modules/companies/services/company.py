from datetime import timedelta
from secrets import token_urlsafe
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import digest, now
from app.integrations.email.client import validate_delivery_settings
from app.modules.auth.repositories.authentication import audit, close_challenges, limit, revoke
from app.modules.auth.services.otp import enqueue
from app.modules.companies.models.company import Company
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.memberships.models.membership import CompanyInvitation, CompanyMembership
from app.modules.users.models.user import User, UserRole


async def company_access(
    db: AsyncSession, company_id: UUID, user_id: UUID, *, manage: bool = False, lock: bool = False,
) -> tuple[Company, CompanyMembership]:
    company = await db.get(Company, company_id, with_for_update=lock)
    member = await db.get(CompanyMembership, (company_id, user_id))
    if not company or not member or not member.active:
        raise HTTPException(404, detail={"code": "COMPANY_NOT_FOUND"})
    if manage and (member.role not in ("OWNER", "ADMIN") or company.status != "approved"):
        raise HTTPException(403, detail={"code": "COMPANY_MANAGEMENT_FORBIDDEN"})
    if company.status == "suspended" and member.role != "OWNER":
        raise HTTPException(404, detail={"code": "COMPANY_NOT_FOUND"})
    return company, member


async def invite(
    db: AsyncSession, company_id: UUID, actor: User, email: str, role: str,
) -> CompanyInvitation:
    company, member = await company_access(db, company_id, actor.id, manage=True, lock=True)
    if role == "ADMIN" and member.role != "OWNER":
        raise HTTPException(403, detail={"code": "OWNER_REQUIRED"})
    validate_delivery_settings()
    settings = get_settings()
    await limit(db, "invite_company", str(company.id), settings.otp_ip_limit, 3600)
    await limit(db, "invite_email", email, settings.otp_email_limit, 3600)
    timestamp = now()
    await db.execute(update(CompanyInvitation).where(
        CompanyInvitation.company_id == company.id, CompanyInvitation.email == email,
        CompanyInvitation.closed_at.is_(None),
    ).values(closed_at=timestamp))
    token = token_urlsafe(32)
    invitation = CompanyInvitation(
        company_id=company.id, email=email, role=role, token_hash=digest(token),
        expires_at=timestamp + timedelta(days=2),
    )
    db.add(invitation)
    enqueue(db, email, "Invitación a una empresa",
            f"{company.brand_name} te invitó como {role}. Código de invitación: {token}",
            invitation.expires_at)
    audit(db, "company_invited", actor.id, company.id)
    return invitation


async def accept(db: AsyncSession, actor: User, token: str) -> CompanyMembership:
    query = select(CompanyInvitation).where(CompanyInvitation.token_hash == digest(token))
    first = await db.scalar(query)
    if first is None:
        raise HTTPException(404, detail={"code": "INVITATION_NOT_FOUND"})
    company = await db.get(Company, first.company_id, with_for_update=True, populate_existing=True)
    invitation = await db.scalar(query.execution_options(populate_existing=True))
    if (not company or company.status != "approved" or invitation is None or invitation.email != actor.email
            or invitation.closed_at or invitation.expires_at <= now()):
        raise HTTPException(404, detail={"code": "INVITATION_NOT_FOUND"})
    if await db.get(CompanyMembership, (company.id, actor.id)):
        raise HTTPException(409, detail={"code": "MEMBERSHIP_EXISTS"})
    member = CompanyMembership(company_id=company.id, user_id=actor.id, role=invitation.role, active=True)
    db.add(member)
    if invitation.role == "EVALUATOR" and await db.get(EvaluatorProfile, actor.id) is None:
        db.add(EvaluatorProfile(user_id=actor.id, status="pending"))
    invitation.closed_at = now()
    audit(db, "invitation_accepted", actor.id, company.id)
    return member


async def update_member(
    db: AsyncSession, company_id: UUID, actor_id: UUID, user_id: UUID, active: bool,
) -> CompanyMembership:
    _, actor = await company_access(db, company_id, actor_id, manage=True, lock=True)
    member = await db.get(CompanyMembership, (company_id, user_id))
    if not member:
        raise HTTPException(404, detail={"code": "MEMBERSHIP_NOT_FOUND"})
    if member.role == "OWNER" or actor_id == user_id or (member.role == "ADMIN" and actor.role != "OWNER"):
        raise HTTPException(403, detail={"code": "MEMBERSHIP_CHANGE_FORBIDDEN"})
    member.active = active
    audit(db, "membership_activated" if active else "membership_suspended", actor_id, user_id)
    return member


async def review_evaluator(db: AsyncSession, actor_id: UUID, user_id: UUID, status: str) -> None:
    await db.get(User, user_id, with_for_update=True)
    evaluator = await db.get(EvaluatorProfile, user_id)
    if not evaluator:
        raise HTTPException(404, detail={"code": "EVALUATOR_NOT_FOUND"})
    evaluator.status = status
    role = await db.get(UserRole, (user_id, "EVALUATOR"))
    if role:
        role.status = "active" if status == "approved" else status
    audit(db, f"evaluator_{status}", actor_id, user_id)


async def review_company(db: AsyncSession, actor_id: UUID, company_id: UUID, status: str) -> None:
    company = await db.get(Company, company_id, with_for_update=True)
    if company is None:
        raise HTTPException(404, detail={"code": "COMPANY_NOT_FOUND"})
    company.status = status
    audit(db, f"company_{status}", actor_id, company_id)


async def account_status(db: AsyncSession, actor_id: UUID, user_id: UUID, active: bool) -> None:
    if actor_id == user_id:
        raise HTTPException(403, detail={"code": "SELF_STATUS_CHANGE_FORBIDDEN"})
    user = await db.get(User, user_id, with_for_update=True)
    if user is None:
        raise HTTPException(404, detail={"code": "USER_NOT_FOUND"})
    if await db.get(UserRole, (user_id, "PLATFORM_ADMIN")):
        raise HTTPException(403, detail={"code": "PLATFORM_ACCOUNT_PROTECTED"})
    user.active = active
    if not active:
        await revoke(db, user_id)
        await close_challenges(db, user_id)
    audit(db, "account_activated" if active else "account_suspended", actor_id, user_id)

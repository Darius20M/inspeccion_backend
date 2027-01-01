from datetime import datetime, timedelta
from secrets import token_urlsafe
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import digest, now
from app.integrations.email.client import validate_delivery_settings
from app.modules.auth.repositories.authentication import audit, close_challenges, limit, revoke
from app.modules.auth.services.otp import enqueue
from app.modules.companies.models.company import Company
from app.modules.companies.schemas.company import InvitationView, MemberView
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.memberships.models.membership import CompanyInvitation, CompanyMembership
from app.modules.memberships.permissions import granted, ordered
from app.modules.users.models.user import User, UserRole


async def company_access(
    db: AsyncSession, company_id: UUID, user_id: UUID, *, manage: bool = False, permission: str | None = None,
    lock: bool = False,
) -> tuple[Company, CompanyMembership]:
    company = await db.get(Company, company_id, with_for_update=lock, populate_existing=lock)
    member = await db.get(CompanyMembership, (company_id, user_id), populate_existing=lock)
    if not company or not member or not member.active:
        raise HTTPException(404, detail={"code": "COMPANY_NOT_FOUND"})
    if manage or permission:
        names = granted(member)
        if not names or company.status != "approved":
            raise HTTPException(403, detail={"code": "COMPANY_MANAGEMENT_FORBIDDEN"})
        if permission == "owner" and member.role != "OWNER":
            raise HTTPException(403, detail={"code": "OWNER_REQUIRED"})
        if permission not in (None, "owner", *names):
            raise HTTPException(403, detail={"code": "COMPANY_PERMISSION_REQUIRED"})
    if company.status == "suspended" and member.role != "OWNER":
        raise HTTPException(404, detail={"code": "COMPANY_NOT_FOUND"})
    return company, member


async def invite(
    db: AsyncSession, company_id: UUID, actor: User, email: str, role: str,
) -> InvitationView:
    company, member = await company_access(db, company_id, actor.id, permission="invite", lock=True)
    require_invitation_permission(member, role)
    invitation = await issue_invitation(db, company, member, actor.id, email, role)
    return invitation_view(invitation, now())


def require_invitation_permission(member: CompanyMembership, role: str) -> None:
    if role == "ADMIN" and member.role != "OWNER":
        raise HTTPException(403, detail={"code": "OWNER_REQUIRED"})


async def issue_invitation(
    db: AsyncSession, company: Company, member: CompanyMembership, actor_id: UUID, email: str, role: str,
) -> CompanyInvitation:
    timestamp = now()
    pending = select(CompanyInvitation).where(
        CompanyInvitation.company_id == company.id, CompanyInvitation.email == email,
        CompanyInvitation.closed_at.is_(None), CompanyInvitation.expires_at > timestamp,
    )
    previous = (await db.scalars(pending)).all()
    for invitation in previous:
        require_invitation_permission(member, invitation.role)
    validate_delivery_settings()
    settings = get_settings()
    await limit(db, "invite_company", str(company.id), settings.otp_ip_limit, 3600)
    await limit(db, "invite_email", email, settings.otp_email_limit, 3600)
    for invitation in previous:
        invitation.closed_at = timestamp
        invitation.closure = "superseded"
    token = token_urlsafe(32)
    invitation = CompanyInvitation(
        id=uuid4(), company_id=company.id, email=email, role=role, token_hash=digest(token),
        expires_at=timestamp + timedelta(days=2),
    )
    db.add(invitation)
    enqueue(db, email, "Invitación a una empresa",
            f"{company.brand_name} te invitó como {role}.\n\n"
            "En CHEQUEAO, inicia sesión con este correo y elige «Aceptar invitación de empresa». "
            "Si todavía no tienes cuenta, regístrate y verifica primero este mismo correo. "
            "El código se usa una vez y vence en 48 horas.\n\n"
            f"Código de invitación: {token}",
            invitation.expires_at)
    audit(db, "company_invited", actor_id, company.id)
    return invitation


def invitation_view(row: CompanyInvitation, timestamp: datetime) -> InvitationView:
    status = row.closure
    if status is None:
        status = "closed" if row.closed_at is not None else "expired" if row.expires_at <= timestamp else "pending"
    return InvitationView(id=row.id, email=row.email, role=row.role, status=status, expires_at=row.expires_at,
                          closed_at=row.closed_at)


async def list_invitations(
    db: AsyncSession, company_id: UUID, actor_id: UUID, after: UUID | None, limit: int,
) -> list[InvitationView]:
    await company_access(db, company_id, actor_id, manage=True)
    query = select(CompanyInvitation).where(CompanyInvitation.company_id == company_id)
    if after is not None:
        query = query.where(CompanyInvitation.id > after)
    rows = await db.scalars(query.order_by(CompanyInvitation.id).limit(limit))
    timestamp = now()
    return [invitation_view(row, timestamp) for row in rows]


async def list_members(
    db: AsyncSession, company_id: UUID, actor_id: UUID, after: UUID | None, limit: int,
) -> list[MemberView]:
    await company_access(db, company_id, actor_id, manage=True)
    query = select(
        CompanyMembership, CompanyMembership.user_id, User.full_name, User.email, CompanyMembership.role, CompanyMembership.active,
        User.active.label("account_active"), EvaluatorProfile.status.label("evaluator_status"),
    ).select_from(CompanyMembership).join(User, User.id == CompanyMembership.user_id).outerjoin(
        EvaluatorProfile, (EvaluatorProfile.user_id == CompanyMembership.user_id)
        & (CompanyMembership.role == "EVALUATOR"),
    ).where(CompanyMembership.company_id == company_id)
    if after is not None:
        query = query.where(CompanyMembership.user_id > after)
    rows = await db.execute(query.order_by(CompanyMembership.user_id).limit(limit))
    return [MemberView(**{key: value for key, value in row.items() if key != "CompanyMembership"},
                       permissions=granted(row["CompanyMembership"])) for row in rows.mappings()]


async def save_permissions(db: AsyncSession, company_id: UUID, actor_id: UUID, user_id: UUID, permissions: list[str]) -> list[str]:
    """Only the owner decides who sees what, and nobody takes anything away from the owner."""
    await company_access(db, company_id, actor_id, permission="owner", lock=True)
    member = await db.get(CompanyMembership, (company_id, user_id))
    if member is None:
        raise HTTPException(404, detail={"code": "MEMBERSHIP_NOT_FOUND"})
    if member.role == "OWNER":
        raise HTTPException(403, detail={"code": "MEMBERSHIP_CHANGE_FORBIDDEN"})
    member.permissions = ordered(permissions)
    audit(db, "company_permissions_saved", actor_id, user_id)
    return granted(member)


async def manage_invitation(
    db: AsyncSession, company_id: UUID, invitation_id: UUID, actor_id: UUID, *, resend: bool,
) -> InvitationView:
    company, member = await company_access(db, company_id, actor_id, permission="invite", lock=True)
    invitation = await db.scalar(select(CompanyInvitation).where(
        CompanyInvitation.company_id == company.id, CompanyInvitation.id == invitation_id,
    ))
    if invitation is None:
        raise HTTPException(404, detail={"code": "INVITATION_NOT_FOUND"})
    require_invitation_permission(member, invitation.role)
    timestamp = now()
    if not resend and invitation.closure == "revoked":
        return invitation_view(invitation, timestamp)
    if invitation.closed_at is not None or invitation.expires_at <= timestamp:
        raise HTTPException(409, detail={"code": "INVITATION_NOT_PENDING"})
    if resend:
        replacement = await issue_invitation(db, company, member, actor_id, invitation.email, invitation.role)
        audit(db, "company_invitation_resent", actor_id, invitation.id)
        return invitation_view(replacement, timestamp)
    invitation.closed_at = timestamp
    invitation.closure = "revoked"
    audit(db, "company_invitation_revoked", actor_id, invitation.id)
    return invitation_view(invitation, timestamp)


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
    invitation.closure = "accepted"
    audit(db, "invitation_accepted", actor.id, company.id)
    return member


async def update_member(
    db: AsyncSession, company_id: UUID, actor_id: UUID, user_id: UUID, active: bool,
) -> CompanyMembership:
    _, actor = await company_access(db, company_id, actor_id, permission="invite", lock=True)
    member = await db.get(CompanyMembership, (company_id, user_id))
    if not member:
        raise HTTPException(404, detail={"code": "MEMBERSHIP_NOT_FOUND"})
    if member.role == "OWNER" or actor_id == user_id or (member.role == "ADMIN" and actor.role != "OWNER"):
        raise HTTPException(403, detail={"code": "MEMBERSHIP_CHANGE_FORBIDDEN"})
    member.active = active
    audit(db, "membership_activated" if active else "membership_suspended", actor_id, user_id)
    return member


async def review_evaluator(
    db: AsyncSession, actor_id: UUID, user_id: UUID, status: str, reason: str | None = None,
) -> None:
    user = await db.get(User, user_id, with_for_update=True)
    evaluator = await db.get(EvaluatorProfile, user_id)
    if not evaluator:
        raise HTTPException(404, detail={"code": "EVALUATOR_NOT_FOUND"})
    if (status == "approved" and evaluator.verification_required
            and (not user.email_verified_at or not evaluator.verification_submitted_at)):
        raise HTTPException(409, detail={"code": "EVALUATOR_DOCUMENTS_REQUIRED"})
    if status == "rejected":
        evaluator.verification_submitted_at = None
    evaluator.verification_corrections = None
    evaluator.status = status
    role = await db.get(UserRole, (user_id, "EVALUATOR"))
    if role:
        role.status = "active" if status == "approved" else status
    audit(db, f"evaluator_{status}", actor_id, user_id, reason)


async def review_company(
    db: AsyncSession, actor_id: UUID, company_id: UUID, status: str, reason: str | None = None,
) -> None:
    company = await db.get(Company, company_id, with_for_update=True)
    if company is None:
        raise HTTPException(404, detail={"code": "COMPANY_NOT_FOUND"})
    # Suspending a rejected company would let a later switch activate it without a review.
    if status == "suspended" and company.status not in {"approved", "suspended"}:
        raise HTTPException(409, detail={"code": "COMPANY_REVIEW_REQUIRED"})
    company.status = status
    audit(db, f"company_{status}", actor_id, company_id, reason)


async def account_status(
    db: AsyncSession, actor_id: UUID, user_id: UUID, active: bool, reason: str | None = None,
) -> None:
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
    audit(db, "account_activated" if active else "account_suspended", actor_id, user_id, reason)

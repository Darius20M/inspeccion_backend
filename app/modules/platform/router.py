from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import StrictBool
from sqlalchemy import func, or_, select, text

from app.api.dependencies import Database
from app.core.security import now
from app.modules.auth.models.authentication import AuthAuditEvent
from app.modules.auth.repositories.authentication import audit, close_challenges, is_platform_admin, revoke
from app.modules.auth.schemas.authentication import Input
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, PlatformAdmin, auth_ip_budget
from app.modules.companies.models.company import Company
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.inspections.models.inspection import Inspection
from app.modules.platform.settings import MODULES, PlatformSetting, PayoutCriteria, payout_criteria, save_setting
from app.modules.users.models.user import User, UserRole

router = APIRouter(tags=["platform administration"], dependencies=[Depends(auth_ip_budget)])
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100_000)]
Search = Annotated[str, Query(max_length=120)]


class Toggle(Input):
    enabled: StrictBool


@router.get("/admin/directory/users")
async def directory_users(
    db: Database, identity: PlatformAdmin, role: Literal["customer", "evaluator", "admin"] | None = None,
    q: Search = "", offset: Offset = 0, limit: Limit = 20, verification_queue: bool = False,
):
    query = select(User, EvaluatorProfile.status, EvaluatorProfile.verification_required,
                   EvaluatorProfile.verification_submitted_at).outerjoin(EvaluatorProfile, EvaluatorProfile.user_id == User.id)
    if role == "evaluator":
        query = query.where(EvaluatorProfile.user_id.is_not(None))
    elif role:
        role_code = "CUSTOMER" if role == "customer" else "PLATFORM_ADMIN"
        query = query.where(select(UserRole.user_id).where(
            UserRole.user_id == User.id, UserRole.role == role_code, UserRole.status == "active",
        ).exists())
    if q := q.strip():
        query = query.where(or_(User.full_name.icontains(q, autoescape=True), User.email.icontains(q, autoescape=True)))
    if verification_queue:
        query = query.where(EvaluatorProfile.status == "pending", EvaluatorProfile.verification_submitted_at.is_not(None))
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = (await db.execute(query.order_by(func.lower(User.full_name), User.id).offset(offset).limit(limit))).all()
    roles_by_user = {}
    if rows:
        for assignment in (await db.scalars(select(UserRole).where(
            UserRole.user_id.in_([row[0].id for row in rows]), UserRole.status == "active",
        ).order_by(UserRole.role))).all():
            roles_by_user.setdefault(assignment.user_id, []).append(assignment.role)
    return {"total": total, "items": [{
        "id": user.id, "full_name": user.full_name, "email": user.email, "active": user.active,
        "verified": user.email_verified_at is not None, "totp": user.mfa_method == "totp", "phone": user.phone,
        "evaluator_status": evaluator_status, "roles": roles_by_user.get(user.id, []),
        "verification_required": bool(required), "verification_submitted_at": submitted_at,
    } for user, evaluator_status, required, submitted_at in rows]}


@router.get("/admin/directory/companies")
async def directory_companies(
    db: Database, identity: PlatformAdmin, q: Search = "", offset: Offset = 0, limit: Limit = 20,
    status: Literal["pending", "approved", "suspended", "rejected"] | None = None,
):
    query = select(Company)
    if status:
        query = query.where(Company.status == status)
    if q := q.strip():
        query = query.where(or_(Company.brand_name.icontains(q, autoescape=True), Company.legal_name.icontains(q, autoescape=True)))
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = (await db.scalars(query.order_by(func.lower(Company.brand_name), Company.id).offset(offset).limit(limit))).all()
    return {"total": total, "items": [{
        "id": row.id, "brand_name": row.brand_name, "legal_name": row.legal_name,
        "country_code": row.country_code, "status": row.status,
    } for row in rows]}


@router.put("/admin/access/{user_id}")
async def change_admin_access(user_id: UUID, data: Toggle, db: Database, identity: PlatformAdmin):
    # Serialize role changes so concurrent operators cannot revoke each other's access.
    await db.execute(text("SELECT pg_advisory_xact_lock(1793390411)"))
    actor = await confirm_current_session(db, identity)
    if not await is_platform_admin(db, actor.id):
        raise HTTPException(403, detail={"code": "PLATFORM_ADMIN_REQUIRED"})
    if user_id == actor.id:
        raise HTTPException(403, detail={"code": "SELF_STATUS_CHANGE_FORBIDDEN"})
    user = await db.get(User, user_id, with_for_update=True)
    if user is None:
        raise HTTPException(404, detail={"code": "USER_NOT_FOUND"})
    role = await db.get(UserRole, (user_id, "PLATFORM_ADMIN"))
    if data.enabled:
        if not user.active or not user.email_verified_at or user.mfa_method != "totp":
            raise HTTPException(409, detail={"code": "ADMIN_ACCESS_REQUIREMENTS"})
        if role is not None and role.status == "active":
            return {"enabled": True}
        if role is None:
            db.add(UserRole(user_id=user_id, role="PLATFORM_ADMIN", status="active"))
        else:
            role.status = "active"
    elif role is None:
        return {"enabled": False}
    else:
        await db.delete(role)
    await revoke(db, user_id)
    await close_challenges(db, user_id)
    audit(db, "admin_access_granted" if data.enabled else "admin_access_revoked", actor.id, user_id)
    return {"enabled": data.enabled}


async def modules_view(db: Database, role: str | None = None):
    rows = (await db.scalars(select(PlatformSetting).where(PlatformSetting.key.startswith("module:")))).all()
    enabled = {row.key.removeprefix("module:"): row.value["enabled"] for row in rows}
    return [{"key": key, "role": audience, "label": label, "description": description, "enabled": enabled.get(key, True)}
            for key, (audience, label, description) in MODULES.items() if role is None or role == audience]


@router.get("/admin/control/modules")
async def read_admin_modules(db: Database, identity: PlatformAdmin):
    return await modules_view(db)


@router.put("/admin/control/modules/{module_key}")
async def update_module(module_key: str, data: Toggle, db: Database, identity: PlatformAdmin):
    if module_key not in MODULES:
        raise HTTPException(404, detail={"code": "MODULE_NOT_FOUND"})
    actor = await confirm_current_session(db, identity)
    await save_setting(db, f"module:{module_key}", {"enabled": data.enabled})
    audit(db, f"{module_key}_{'enabled' if data.enabled else 'disabled'}", actor.id)
    return {"enabled": data.enabled}


@router.get("/me/evaluator/modules")
async def read_evaluator_modules(db: Database, identity: CurrentUser):
    return await modules_view(db, "evaluator")


@router.get("/admin/control/criteria/payout")
async def read_payout_criteria(db: Database, identity: PlatformAdmin) -> PayoutCriteria:
    return await payout_criteria(db)


@router.put("/admin/control/criteria/payout")
async def update_payout_criteria(data: PayoutCriteria, db: Database, identity: PlatformAdmin) -> PayoutCriteria:
    actor = await confirm_current_session(db, identity)
    await save_setting(db, "criteria:payout", data.model_dump())
    audit(db, "payout_criteria_updated", actor.id)
    return data


@router.get("/admin/control/audit")
async def read_audit(db: Database, identity: PlatformAdmin, limit: Limit = 25, offset: Offset = 0):
    events = (await db.execute(select(AuthAuditEvent, User.full_name).outerjoin(
        User, User.id == AuthAuditEvent.actor_id,
    ).order_by(AuthAuditEvent.occurred_at.desc(), AuthAuditEvent.id).offset(offset).limit(limit + 1))).all()
    return {"has_more": len(events) > limit, "items": [{
        "id": event.id, "action": event.action, "actor": actor, "target_id": event.target_id,
        "occurred_at": event.occurred_at,
    } for event, actor in events[:limit]]}


@router.get("/admin/control/overview")
async def overview(db: Database, identity: PlatformAdmin):
    today = now().astimezone(ZoneInfo("America/Santo_Domingo")).date()
    dates = [today - timedelta(days=days) for days in range(6, -1, -1)]
    day = func.date(func.timezone("America/Santo_Domingo", Inspection.started_at))
    rows = (await db.execute(select(day, func.count()).where(day >= dates[0]).group_by(day))).all()
    counts = dict(rows)
    return {
        "customers": await db.scalar(select(func.count()).select_from(UserRole).where(
            UserRole.role == "CUSTOMER", UserRole.status == "active",
        )),
        "evaluators": await db.scalar(select(func.count()).select_from(EvaluatorProfile)),
        "pending_evaluators": await db.scalar(select(func.count()).select_from(EvaluatorProfile).where(
            EvaluatorProfile.status == "pending",
        )),
        "companies": await db.scalar(select(func.count()).select_from(Company)),
        "pending_companies": await db.scalar(select(func.count()).select_from(Company).where(Company.status == "pending")),
        "inspections": await db.scalar(select(func.count()).select_from(Inspection)),
        "inspection_activity": [{"date": value, "count": counts.get(value, 0)} for value in dates],
    }

from uuid import UUID

from fastapi import APIRouter, Depends

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, PlatformAdmin, require_app_key
from app.modules.companies.schemas.company import AcceptInvitation, AccountStatus, InvitationInput, MembershipStatus, Review
from app.modules.companies.services import company

router = APIRouter(prefix="/companies", tags=["companies"], dependencies=[Depends(require_app_key)])
admin = APIRouter(prefix="/admin", tags=["administration"], dependencies=[Depends(require_app_key)])


@router.get("/{company_id}")
async def get_company(company_id: UUID, db: Database, identity: CurrentUser):
    row, membership = await company.company_access(db, company_id, identity.user.id)
    return {"id": row.id, "brand_name": row.brand_name, "legal_name": row.legal_name,
            "country_code": row.country_code, "status": row.status, "role": membership.role}


@router.post("/{company_id}/invitations", status_code=202)
async def create_invitation(company_id: UUID, data: InvitationInput, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    invitation = await company.invite(db, company_id, user, str(data.email).casefold(), data.role)
    return {"role": invitation.role, "expires_at": invitation.expires_at}


@router.post("/invitations/accept")
async def accept_invitation(data: AcceptInvitation, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    member = await company.accept(db, user, data.invitation_token)
    return {"company_id": member.company_id, "role": member.role, "active": member.active}


@router.patch("/{company_id}/members/{user_id}")
async def update_member(company_id: UUID, user_id: UUID, data: MembershipStatus, db: Database,
                        identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    member = await company.update_member(db, company_id, user.id, user_id, data.active)
    return {"user_id": member.user_id, "role": member.role, "active": member.active}


@admin.patch("/evaluators/{user_id}/status")
async def evaluator_status(user_id: UUID, data: Review, db: Database, identity: PlatformAdmin):
    await company.review_evaluator(db, identity.user.id, user_id, data.status)
    return {"status": data.status}


@admin.patch("/companies/{company_id}/status")
async def company_status(company_id: UUID, data: Review, db: Database, identity: PlatformAdmin):
    await company.review_company(db, identity.user.id, company_id, data.status)
    return {"status": data.status}


@admin.patch("/users/{user_id}/status")
async def account_status(user_id: UUID, data: AccountStatus, db: Database, identity: PlatformAdmin):
    await company.account_status(db, identity.user.id, user_id, data.active)
    return {"active": data.active}

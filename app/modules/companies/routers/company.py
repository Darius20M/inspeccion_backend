from uuid import UUID

from fastapi import APIRouter, Depends

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, PlatformAdmin, auth_ip_budget
from app.modules.catalog.routers.service_type import PageLimit
from app.modules.companies.schemas.company import (
    AcceptInvitation, AccountStatus, InvitationInput, InvitationView, MembershipStatus, MemberView, Review,
)
from app.modules.companies.schemas.team_pay import PermissionsInput
from app.modules.memberships.permissions import granted
from app.modules.platform.settings import require_module
from app.modules.companies.services import company

router = APIRouter(prefix="/companies", tags=["companies"], dependencies=[Depends(auth_ip_budget)])
admin = APIRouter(prefix="/admin", tags=["administration"], dependencies=[Depends(auth_ip_budget)])


@router.get("/{company_id}")
async def get_company(company_id: UUID, db: Database, identity: CurrentUser):
    row, membership = await company.company_access(db, company_id, identity.user.id)
    return {"id": row.id, "brand_name": row.brand_name, "legal_name": row.legal_name,
            "country_code": row.country_code, "status": row.status, "role": membership.role, "permissions": granted(membership)}


@router.get("/{company_id}/members", response_model=list[MemberView])
async def list_members(
    company_id: UUID, db: Database, identity: CurrentUser, after: UUID | None = None, limit: PageLimit = 30,
):
    return await company.list_members(db, company_id, identity.user.id, after, limit)


@router.get("/{company_id}/invitations", response_model=list[InvitationView])
async def list_invitations(
    company_id: UUID, db: Database, identity: CurrentUser, after: UUID | None = None, limit: PageLimit = 30,
):
    return await company.list_invitations(db, company_id, identity.user.id, after, limit)


@router.post("/{company_id}/invitations", status_code=202, response_model=InvitationView, dependencies=[Depends(require_module("company_team"))])
async def create_invitation(company_id: UUID, data: InvitationInput, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return await company.invite(db, company_id, user, str(data.email).casefold(), data.role)


@router.post("/{company_id}/invitations/{invitation_id}/resend", status_code=202, response_model=InvitationView, dependencies=[Depends(require_module("company_team"))])
async def resend_invitation(company_id: UUID, invitation_id: UUID, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return await company.manage_invitation(db, company_id, invitation_id, user.id, resend=True)


@router.post("/{company_id}/invitations/{invitation_id}/revoke", response_model=InvitationView)
async def revoke_invitation(company_id: UUID, invitation_id: UUID, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return await company.manage_invitation(db, company_id, invitation_id, user.id, resend=False)


@router.post("/invitations/accept")
async def accept_invitation(data: AcceptInvitation, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    member = await company.accept(db, user, data.invitation_token)
    return {"company_id": member.company_id, "role": member.role, "active": member.active}


@router.patch("/{company_id}/members/{user_id}", dependencies=[Depends(require_module("company_team"))])
async def update_member(company_id: UUID, user_id: UUID, data: MembershipStatus, db: Database,
                        identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    member = await company.update_member(db, company_id, user.id, user_id, data.active)
    return {"user_id": member.user_id, "role": member.role, "active": member.active}


@router.put("/{company_id}/members/{user_id}/permissions")
async def save_permissions(company_id: UUID, user_id: UUID, data: PermissionsInput, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    return {"permissions": await company.save_permissions(db, company_id, user.id, user_id, data.permissions)}


@admin.patch("/evaluators/{user_id}/status")
async def evaluator_status(user_id: UUID, data: Review, db: Database, identity: PlatformAdmin):
    await company.review_evaluator(db, identity.user.id, user_id, data.status, data.reason)
    return {"status": data.status}


@admin.patch("/companies/{company_id}/status")
async def company_status(company_id: UUID, data: Review, db: Database, identity: PlatformAdmin):
    await company.review_company(db, identity.user.id, company_id, data.status, data.reason)
    return {"status": data.status}


@admin.patch("/users/{user_id}/status")
async def account_status(user_id: UUID, data: AccountStatus, db: Database, identity: PlatformAdmin):
    await company.account_status(db, identity.user.id, user_id, data.active, data.reason)
    return {"active": data.active}

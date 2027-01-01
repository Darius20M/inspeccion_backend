from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response

from app.api.dependencies import Database
from app.modules.auth.repositories.authentication import limit
from app.modules.auth.services.authentication import confirm_current_session, request_ip
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.inspections.schemas.care import (
    CarePlanInput,
    CarePlanView,
    CareRequest,
    CreatedReportShare,
    FindingResolutionInput,
    PublicReportView,
    ReportShareInput,
    ReportShareView,
)
from app.modules.inspections.schemas.inspection import FieldKey
from app.modules.inspections.services.care import (
    care_plan,
    create_share,
    customer_inspection,
    list_shares,
    public_report,
    resolve_finding,
    revoke_share,
    set_reminders,
)
from app.modules.pricing.services.quote import require_customer

router = APIRouter(tags=["inspection care"], dependencies=[Depends(auth_ip_budget)])


async def owner(db: Database, identity, inspection_id: UUID, *, write: bool = False):
    actor = await confirm_current_session(db, identity) if write else identity.user
    await require_customer(db, actor.id)
    return actor, await customer_inspection(db, inspection_id, actor.id, lock=write)


async def plan_view(db: Database, inspection) -> CarePlanView:
    # Imported here: the workshops build on the care plan.
    from app.modules.workshops.services.requests import plan_requests

    plan, live = await care_plan(db, inspection), await plan_requests(db, inspection.id)
    for item in plan.items:
        # A repaired finding keeps its visit, where the warranty is; one reopened later starts over.
        if (request := live.get(item.key)) and (request["status"] == "done") == (item.resolved_at is not None):
            item.request = CareRequest(**request)
    return plan


@router.get("/inspections/{inspection_id}/care-plan", response_model=CarePlanView)
async def read_care_plan(inspection_id: UUID, db: Database, identity: CurrentUser):
    _, inspection = await owner(db, identity, inspection_id)
    return await plan_view(db, inspection)


@router.put("/inspections/{inspection_id}/care-plan", response_model=CarePlanView)
async def save_care_plan(inspection_id: UUID, data: CarePlanInput, db: Database, identity: CurrentUser):
    _, inspection = await owner(db, identity, inspection_id, write=True)
    await set_reminders(db, inspection, data.reminders)
    return await plan_view(db, inspection)


@router.put("/inspections/{inspection_id}/care-plan/findings/{key}", response_model=CarePlanView)
async def save_finding_resolution(inspection_id: UUID, key: FieldKey, data: FindingResolutionInput,
                                  db: Database, identity: CurrentUser):
    from app.modules.workshops.services.requests import close_resolved

    actor, inspection = await owner(db, identity, inspection_id, write=True)
    await resolve_finding(db, inspection, key, data.resolved)
    if data.resolved:
        await close_resolved(db, inspection, actor.id)
    return await plan_view(db, inspection)


@router.post("/inspections/{inspection_id}/report/shares", status_code=201, response_model=CreatedReportShare)
async def share_report(inspection_id: UUID, data: ReportShareInput, db: Database, identity: CurrentUser):
    actor, inspection = await owner(db, identity, inspection_id, write=True)
    await limit(db, "inspection_report_share", str(actor.id), 20, 3600)
    return await create_share(db, inspection, actor.id, data)


@router.get("/inspections/{inspection_id}/report/shares", response_model=list[ReportShareView])
async def read_report_shares(inspection_id: UUID, db: Database, identity: CurrentUser):
    _, inspection = await owner(db, identity, inspection_id)
    return await list_shares(db, inspection)


@router.delete("/inspections/{inspection_id}/report/shares/{share_id}", status_code=204, response_class=Response)
async def revoke_report_share(inspection_id: UUID, share_id: UUID, db: Database, identity: CurrentUser):
    actor, inspection = await owner(db, identity, inspection_id, write=True)
    await revoke_share(db, inspection, share_id, actor.id)
    return Response(status_code=204)


@router.get("/report-shares/{token}", response_model=PublicReportView)
async def read_shared_report(token: str, request: Request, response: Response, db: Database):
    await limit(db, "report_share_view_ip", request_ip(request), 120, 900)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return await public_report(db, token)

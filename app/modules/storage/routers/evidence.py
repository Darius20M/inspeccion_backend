from uuid import UUID

from fastapi import APIRouter, Depends

from app.api.dependencies import Database
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.repositories.inspection import inspection_access
from app.modules.storage.schemas.evidence import (
    EvidenceView,
    UploadEvidence,
    UploadGrant,
)
from app.modules.storage.services.evidence import (
    confirm_upload,
    download_evidence,
    issue_upload,
    list_evidence,
    remove_evidence,
)

router = APIRouter(prefix="/inspections/{inspection_id}/evidence", tags=["evidence"],
                   dependencies=[Depends(auth_ip_budget)])


@router.post("/upload-url", response_model=UploadGrant)
async def create_upload_url(inspection_id: UUID, data: UploadEvidence, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    access = await inspection_access(db, actor.id, Inspection.id == inspection_id, write=True)
    return await issue_upload(db, access, data, actor.id)


@router.post("/{evidence_id}/confirm", response_model=EvidenceView)
async def verify_evidence(inspection_id: UUID, evidence_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    access = await inspection_access(db, actor.id, Inspection.id == inspection_id, write=True)
    return await confirm_upload(db, access, evidence_id, actor.id)


@router.get("", response_model=list[EvidenceView])
async def inspection_evidence(inspection_id: UUID, db: Database, identity: CurrentUser):
    access = await inspection_access(db, identity.user.id, Inspection.id == inspection_id)
    return await list_evidence(db, access)


@router.get("/{evidence_id}/download", response_model=EvidenceView)
async def evidence_download(inspection_id: UUID, evidence_id: UUID, db: Database, identity: CurrentUser):
    access = await inspection_access(db, identity.user.id, Inspection.id == inspection_id)
    return await download_evidence(db, access, evidence_id)


@router.delete("/{evidence_id}", status_code=204)
async def delete_evidence(inspection_id: UUID, evidence_id: UUID, db: Database, identity: CurrentUser):
    actor = await confirm_current_session(db, identity)
    access = await inspection_access(db, actor.id, Inspection.id == inspection_id, write=True)
    await remove_evidence(db, access, evidence_id, actor.id)

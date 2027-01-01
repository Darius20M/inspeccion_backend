import asyncio
from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select

from app.api.dependencies import Database
from app.core.config import get_settings
from app.core.security import cipher, now
from app.modules.auth.models.authentication import AuthAuditEvent
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.schemas.authentication import Input
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.otp import enqueue
from app.modules.auth.services.authorization import CurrentUser, PlatformAdmin, auth_ip_budget, is_private_admin_gateway
from app.modules.evaluators.models.evaluator import EvaluatorIdentityDocument, EvaluatorProfile
from app.modules.storage.services.profile_photo import MAX_PROFILE_PHOTO_LENGTH, sanitize_profile_photo
from app.modules.users.models.user import User, UserRole

DocumentKind = Literal["id_front", "id_back", "driver_license", "selfie"]
DOCUMENTS = frozenset(("id_front", "id_back", "driver_license", "selfie"))
CorrectionReason = Literal["blurry", "cropped", "glare", "expired", "other"]
DOCUMENT_NAMES = {"id_front": "Frente de la cédula", "id_back": "Reverso de la cédula",
                  "driver_license": "Licencia de conducir", "selfie": "Foto del rostro"}
REASONS = {"blurry": "se ve borrosa", "cropped": "sale cortada", "glare": "tiene reflejo", "expired": "el documento está vencido",
           "other": "no se lee bien"}
KEY_NAME = "evaluator_document_encryption_key"
router = APIRouter(tags=["evaluator verification"], dependencies=[Depends(auth_ip_budget)])


class Upload(Input):
    image: Annotated[str, StringConstraints(min_length=1, max_length=MAX_PROFILE_PHOTO_LENGTH)]


class Verification(BaseModel):
    status: Literal["pending", "approved", "rejected", "suspended"]
    submitted_at: datetime | None
    documents: list[DocumentKind]
    corrections: dict[DocumentKind, CorrectionReason] = {}


class Corrections(Input):
    documents: Annotated[dict[DocumentKind, CorrectionReason], Field(min_length=1)]


async def application(db: Database, user_id: UUID) -> EvaluatorProfile:
    row = await db.get(EvaluatorProfile, user_id, populate_existing=True)
    if row is None or not row.verification_required:
        raise HTTPException(404, detail={"code": "EVALUATOR_VERIFICATION_NOT_FOUND"})
    return row


async def document_kinds(db: Database, user_id: UUID) -> list[str]:
    return list(await db.scalars(select(EvaluatorIdentityDocument.kind)
                                 .where(EvaluatorIdentityDocument.user_id == user_id)
                                 .order_by(EvaluatorIdentityDocument.kind)))


def state(row: EvaluatorProfile, documents: list[str]) -> dict:
    return {"status": row.status, "submitted_at": row.verification_submitted_at, "documents": documents,
            "corrections": row.verification_corrections or {}}


def private_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


@router.get("/me/evaluator-verification", response_model=Verification)
async def read_verification(db: Database, identity: CurrentUser, response: Response):
    row = await application(db, identity.user.id)
    private_headers(response)
    return state(row, await document_kinds(db, row.user_id))


@router.put("/me/evaluator-verification/documents/{kind}", response_model=Verification)
async def upload_identity_document(
    kind: DocumentKind, data: Upload, db: Database, identity: CurrentUser, request: Request, response: Response,
):
    if request.url.scheme != "https":
        raise HTTPException(403, detail={"code": "EVALUATOR_VERIFICATION_HTTPS_REQUIRED"})
    await application(db, identity.user.id)
    encryption = cipher(KEY_NAME)
    cleaned = await asyncio.to_thread(sanitize_profile_photo, data.image, "EVALUATOR_DOCUMENT_INVALID", size=1800)
    user = await confirm_current_session(db, identity)
    row = await application(db, user.id)
    if row.status not in ("pending", "rejected") or row.verification_submitted_at:
        raise HTTPException(409, detail={"code": "EVALUATOR_VERIFICATION_CLOSED"})
    document = await db.get(EvaluatorIdentityDocument, (row.user_id, kind))
    if document is None:
        document = EvaluatorIdentityDocument(user_id=row.user_id, kind=kind)
        db.add(document)
    document.encrypted_image = encryption.encrypt(cleaned.encode("ascii"))
    if kind in (row.verification_corrections or {}):
        row.verification_corrections = {key: value for key, value in row.verification_corrections.items() if key != kind} or None
    private_headers(response)
    return state(row, await document_kinds(db, row.user_id))


@router.post("/me/evaluator-verification/submit", response_model=Verification)
async def submit_verification(db: Database, identity: CurrentUser, response: Response):
    user = await confirm_current_session(db, identity)
    row = await application(db, user.id)
    documents = await document_kinds(db, row.user_id)
    if row.status not in ("pending", "rejected"):
        raise HTTPException(409, detail={"code": "EVALUATOR_VERIFICATION_CLOSED"})
    if not row.verification_submitted_at:
        if set(documents) != DOCUMENTS or row.verification_corrections:
            raise HTTPException(409, detail={"code": "EVALUATOR_DOCUMENTS_REQUIRED"})
        row.status = "pending"
        row.verification_submitted_at = now()
        role = await db.get(UserRole, (user.id, "EVALUATOR"))
        if role:
            role.status = "pending"
        audit(db, "evaluator_verification_submitted", user.id)
    private_headers(response)
    return state(row, documents)


@router.get("/admin/evaluators/{user_id}/verification", response_model=Verification)
async def read_review(user_id: UUID, db: Database, identity: PlatformAdmin, response: Response):
    row = await application(db, user_id)
    if not row.verification_submitted_at:
        raise HTTPException(404, detail={"code": "EVALUATOR_VERIFICATION_NOT_FOUND"})
    private_headers(response)
    return state(row, await document_kinds(db, row.user_id))


@router.post("/admin/evaluators/{user_id}/verification/reminder", status_code=204)
async def remind_documents(user_id: UUID, db: Database, identity: PlatformAdmin):
    """Email an applicant the photos that are still missing, at most once a day."""
    actor = await confirm_current_session(db, identity)
    user = await db.get(User, user_id, with_for_update=True)
    row = await application(db, user_id)
    if row.status not in ("pending", "rejected") or row.verification_submitted_at:
        raise HTTPException(409, detail={"code": "EVALUATOR_VERIFICATION_CLOSED"})
    settings = get_settings()
    if not (settings.mail_encryption_key and settings.smtp_host and settings.smtp_from):
        raise HTTPException(503, detail={"code": "EMAIL_UNAVAILABLE"})
    if await db.scalar(select(AuthAuditEvent.id).where(
        AuthAuditEvent.action == "evaluator_documents_reminded", AuthAuditEvent.target_id == user_id,
        AuthAuditEvent.occurred_at > now() - timedelta(days=1),
    ).limit(1)):
        raise HTTPException(409, detail={"code": "DOCUMENTS_ALREADY_REMINDED"})
    saved = await document_kinds(db, user_id)
    pending = [name for kind, name in DOCUMENT_NAMES.items() if kind not in saved or kind in (row.verification_corrections or {})]
    photos = "\n".join(f"- {name}" for name in pending) or "- Abre la solicitud y toca «Enviar a revisión»."
    enqueue(db, user.email, "Termina tu solicitud de evaluador",
            f"Hola, {user.full_name}.\n\nPara aprobar tu cuenta todavía necesitamos:\n{photos}\n\n"
            "Abre CHEQUEAO y completa tu solicitud.", now() + timedelta(days=7))
    audit(db, "evaluator_documents_reminded", actor.id, user_id)


@router.post("/admin/evaluators/{user_id}/verification/corrections", response_model=Verification)
async def request_corrections(user_id: UUID, data: Corrections, db: Database, identity: PlatformAdmin, response: Response):
    """Ask for specific photos again while keeping the ones that are already fine."""
    actor = await confirm_current_session(db, identity)
    user = await db.get(User, user_id, with_for_update=True)
    row = await application(db, user_id)
    if row.status != "pending" or not row.verification_submitted_at:
        raise HTTPException(409, detail={"code": "EVALUATOR_VERIFICATION_CLOSED"})
    row.status = "rejected"
    row.verification_submitted_at = None
    row.verification_corrections = dict(data.documents)
    role = await db.get(UserRole, (user_id, "EVALUATOR"))
    if role:
        role.status = "rejected"
    audit(db, "evaluator_photos_requested", actor.id, user_id)
    settings = get_settings()
    if settings.mail_encryption_key and settings.smtp_host and settings.smtp_from:
        photos = "\n".join(f"- {DOCUMENT_NAMES[kind]}: {REASONS[reason]}." for kind, reason in data.documents.items())
        enqueue(db, user.email, "Necesitamos otra foto para aprobar tu cuenta",
                f"Hola, {user.full_name}.\n\nRevisamos tus documentos y necesitamos que repitas esto:\n{photos}\n\n"
                "Las demás fotos están bien. Abre CHEQUEAO para enviarla.", now() + timedelta(days=7))
    private_headers(response)
    return state(row, await document_kinds(db, user_id))


@router.get("/admin/evaluators/{user_id}/verification/documents/{kind}")
async def review_identity_document(
    user_id: UUID, kind: DocumentKind, db: Database, identity: PlatformAdmin, request: Request, response: Response,
):
    if request.url.scheme != "https" and not is_private_admin_gateway(request):
        raise HTTPException(403, detail={"code": "EVALUATOR_VERIFICATION_HTTPS_REQUIRED"})
    row = await application(db, user_id)
    document = await db.get(EvaluatorIdentityDocument, (user_id, kind)) if row.verification_submitted_at else None
    if document is None:
        raise HTTPException(404, detail={"code": "EVALUATOR_VERIFICATION_NOT_FOUND"})
    try:
        image = cipher(KEY_NAME).decrypt(document.encrypted_image).decode("ascii")
    except InvalidToken:
        raise HTTPException(503, detail={"code": "EVALUATOR_DOCUMENT_UNAVAILABLE"}) from None
    private_headers(response)
    return {"image": image}

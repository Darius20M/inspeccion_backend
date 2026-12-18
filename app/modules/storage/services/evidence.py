from datetime import UTC, timedelta
from hashlib import sha256
from io import BytesIO
from math import ceil
from uuid import UUID

from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.security import now
from app.integrations.storage import client as storage
from app.modules.auth.repositories.authentication import audit
from app.modules.inspections.models.inspection import MAX_EVIDENCE
from app.modules.inspections.repositories.inspection import InspectionAccess
from app.modules.inspections.services.inspection import (
    editable_inspection,
    require_inspection,
)
from app.modules.storage.models.evidence import MAX_UPLOAD_BYTES, Evidence
from app.modules.storage.schemas.evidence import (
    EvidenceView,
    UploadEvidence,
    UploadGrant,
)

ACCEPTED_IMAGE_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
MAX_IMAGE_PIXELS = 20_000_000
UPLOAD_RETENTION = timedelta(hours=24)


def staging_key(evidence: Evidence) -> str:
    return storage.object_key(evidence.inspection_id, "uploads", f"{evidence.id}")


def photo_key(evidence: Evidence) -> str:
    return storage.object_key(evidence.inspection_id, "photos", f"{evidence.id}.jpg")


def unavailable_storage() -> HTTPException:
    return HTTPException(503, detail={"code": "INSPECTION_STORAGE_UNAVAILABLE"})


async def find_evidence(db: AsyncSession, inspection_id: UUID, evidence_id: UUID, *, lock: bool = False) -> Evidence:
    query = select(Evidence).where(
        Evidence.id == evidence_id, Evidence.inspection_id == inspection_id, Evidence.status != "removed",
    ).execution_options(populate_existing=True)
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, detail={"code": "EVIDENCE_NOT_FOUND"})
    return row


def evidence_view(evidence: Evidence, *, url: str | None = None, ttl: int | None = None) -> EvidenceView:
    verified = evidence.status == "verified"
    return EvidenceView(
        id=evidence.id, client_id=evidence.client_id, caption=evidence.caption, status=evidence.status,
        size_bytes=evidence.uploaded_size if verified else evidence.source_size,
        content_type="image/jpeg" if verified else evidence.source_mime, download_url=url,
        sha256=evidence.verified_sha256 if verified else evidence.source_sha256,
        expires_at=now() + timedelta(seconds=ttl) if ttl else None,
    )


async def issue_upload(
    db: AsyncSession, access: InspectionAccess, data: UploadEvidence, actor_id: UUID,
) -> UploadGrant:
    inspection = editable_inspection(access)
    evidence = await db.scalar(select(Evidence).where(
        Evidence.inspection_id == inspection.id, Evidence.client_id == data.client_id,
    ).with_for_update())
    timestamp = now()
    ttl = get_settings().storage_url_ttl_seconds
    if evidence is None:
        current = await db.scalar(select(func.count(Evidence.id)).where(
            Evidence.inspection_id == inspection.id, Evidence.status != "removed",
        ))
        if current >= MAX_EVIDENCE:
            raise HTTPException(409, detail={"code": "INSPECTION_EVIDENCE_LIMIT"})
        evidence = Evidence(
            inspection_id=inspection.id, client_id=data.client_id, source_mime=data.content_type,
            source_size=data.size_bytes, source_sha256=data.sha256, caption=data.caption,
            status="uploading", upload_expires_at=timestamp + timedelta(seconds=ttl),
            cleanup_at=timestamp + UPLOAD_RETENTION,
        )
        db.add(evidence)
        await db.flush()
        audit(db, "inspection_evidence_requested", actor_id, evidence.id)
    else:
        if (evidence.source_mime, evidence.source_size, evidence.source_sha256, evidence.caption) != (
            data.content_type, data.size_bytes, data.sha256, data.caption,
        ) or evidence.status == "removed":
            raise HTTPException(409, detail={"code": "EVIDENCE_CLIENT_ID_CONFLICT"})
        if evidence.status == "verified":
            return UploadGrant(evidence_id=evidence.id, status="verified", upload_url=None, headers={}, expires_at=None)
        remaining = (evidence.upload_expires_at - timestamp).total_seconds()
        if remaining < 1:
            evidence.upload_expires_at = timestamp + timedelta(seconds=ttl)
            evidence.cleanup_at = timestamp + UPLOAD_RETENTION
        else:
            ttl = ceil(remaining)

    try:
        url = storage.upload_url(staging_key(evidence), evidence.source_mime, evidence.source_size, ttl)
    except storage.StorageUnavailable:
        raise unavailable_storage() from None
    return UploadGrant(
        evidence_id=evidence.id, status="uploading", upload_url=url,
        headers={"Content-Type": evidence.source_mime, "Content-Length": str(evidence.source_size)},
        expires_at=evidence.upload_expires_at.astimezone(UTC),
    )


def normalize_image(contents: bytes, mime: str) -> bytes:
    with Image.open(BytesIO(contents), formats=list(ACCEPTED_IMAGE_FORMATS.values())) as image:
        if (image.format != ACCEPTED_IMAGE_FORMATS[mime] or image.width * image.height > MAX_IMAGE_PIXELS
                or getattr(image, "is_animated", False)):
            raise ValueError("Invalid image")
        with ImageOps.exif_transpose(image).convert("RGB") as photo:
            photo.thumbnail((2048, 2048))
            photo.info.clear()
            with BytesIO() as output:
                photo.save(output, format="JPEG", quality=86)
                contents = output.getvalue()
    if len(contents) > MAX_UPLOAD_BYTES:
        raise ValueError("Normalized image exceeds size limit")
    return contents


def verify_and_store(evidence: Evidence) -> tuple[int, str]:
    contents = storage.read_object(staging_key(evidence), evidence.source_size)
    if sha256(contents).hexdigest() != evidence.source_sha256:
        raise ValueError("Checksum mismatch")
    normalized = normalize_image(contents, evidence.source_mime)
    storage.write_object(photo_key(evidence), normalized, "image/jpeg")
    return len(normalized), sha256(normalized).hexdigest()


async def confirm_upload(
    db: AsyncSession, access: InspectionAccess, evidence_id: UUID, actor_id: UUID,
) -> EvidenceView:
    inspection = require_inspection(access)
    evidence = await find_evidence(db, inspection.id, evidence_id, lock=True)
    if evidence.status == "verified":
        return evidence_view(evidence)
    editable_inspection(access)
    try:
        size, digest = await run_in_threadpool(verify_and_store, evidence)
    except storage.ObjectMissing:
        raise HTTPException(409, detail={"code": "EVIDENCE_UPLOAD_MISSING"}) from None
    except (storage.InvalidObjectSize, UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError,
            ValueError):
        raise HTTPException(422, detail={"code": "EVIDENCE_FILE_INVALID"}) from None
    except storage.StorageUnavailable:
        raise unavailable_storage() from None
    evidence.uploaded_size = size
    evidence.verified_sha256 = digest
    evidence.status = "verified"
    evidence.verified_at = now()
    # The signed PUT can be reused until it expires. It only writes staging,
    # so the verified copy remains immutable and staging can be removed later.
    evidence.cleanup_at = max(evidence.upload_expires_at, now()) + timedelta(seconds=2)
    audit(db, "inspection_evidence_verified", actor_id, evidence.id)
    return evidence_view(evidence)


async def remove_evidence(db: AsyncSession, access: InspectionAccess, evidence_id: UUID, actor_id: UUID) -> None:
    inspection = editable_inspection(access)
    evidence = await db.get(Evidence, evidence_id, with_for_update=True, populate_existing=True)
    if evidence is None or evidence.inspection_id != inspection.id:
        raise HTTPException(404, detail={"code": "EVIDENCE_NOT_FOUND"})
    if evidence.status != "removed":
        if any(str(evidence.id) in answer.get("evidence_ids", []) for answer in inspection.answers.values()):
            raise HTTPException(409, detail={"code": "EVIDENCE_LINKED"})
        evidence.status = "removed"
        evidence.cleanup_at = max(evidence.upload_expires_at, now()) + timedelta(seconds=2)
        audit(db, "inspection_evidence_removed", actor_id, evidence.id)


async def list_evidence(db: AsyncSession, access: InspectionAccess) -> list[EvidenceView]:
    inspection = require_inspection(access)
    query = select(Evidence).where(Evidence.inspection_id == inspection.id, Evidence.status != "removed")
    if not access.assigned:
        query = query.where(Evidence.status == "verified")
    return [evidence_view(row) for row in (await db.scalars(query.order_by(Evidence.id))).all()]


async def download_evidence(db: AsyncSession, access: InspectionAccess, evidence_id: UUID) -> EvidenceView:
    inspection = require_inspection(access)
    evidence = await find_evidence(db, inspection.id, evidence_id)
    if evidence.status != "verified":
        raise HTTPException(404, detail={"code": "EVIDENCE_NOT_FOUND"})
    ttl = get_settings().storage_url_ttl_seconds
    try:
        url = storage.download_url(photo_key(evidence), f"foto-{evidence.id}.jpg", ttl)
    except storage.StorageUnavailable:
        raise unavailable_storage() from None
    return evidence_view(evidence, url=url, ttl=ttl)


async def clean_evidence(db: AsyncSession) -> bool:
    query = select(Evidence).where(Evidence.cleanup_at <= now()).order_by(Evidence.cleanup_at).limit(1)
    row = await db.scalar(query.with_for_update(skip_locked=True))
    if row is None:
        return False
    try:
        await run_in_threadpool(storage.delete_object, staging_key(row))
        if row.status != "verified":
            await run_in_threadpool(storage.delete_object, photo_key(row))
            row.status = "removed"
    except storage.StorageUnavailable:
        row.cleanup_at = now() + timedelta(minutes=5)
        return True
    row.cleanup_at = None
    return True

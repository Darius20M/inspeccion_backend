from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import now
from app.modules.auth.models.legal import LegalConsent, LegalPublication

PUBLICATION_LOCK = 72360182


async def current_publication(db: AsyncSession) -> LegalPublication | None:
    return await db.scalar(select(LegalPublication).order_by(
        LegalPublication.published_at.desc(), LegalPublication.version.desc(),
    ).limit(1))


def legal_view(publication: LegalPublication | None) -> dict | None:
    if publication is None:
        return None
    return {key: getattr(publication, key) for key in (
        "version", "terms_url", "privacy_url", "published_at", "terms_sections", "privacy_sections")}


async def registration_consent(db: AsyncSession, version: str | None) -> str | None:
    await db.execute(text("select pg_advisory_xact_lock_shared(:key)"), {"key": PUBLICATION_LOCK})
    publication = await current_publication(db)
    if publication and version != publication.version:
        raise HTTPException(409, detail={"code": "LEGAL_CONSENT_REQUIRED"})
    return publication.version if publication else None


def record_consent(db: AsyncSession, user_id: UUID, version: str | None) -> None:
    if version:
        db.add(LegalConsent(user_id=user_id, version=version, accepted_at=now()))

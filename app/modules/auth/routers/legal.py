from fastapi import APIRouter, Depends, HTTPException
from pydantic import HttpUrl, field_validator
from sqlalchemy import text

from app.api.dependencies import Database
from app.core.security import now
from app.modules.auth.models.legal import LegalPublication
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.schemas.authentication import Input, LegalVersion
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import PlatformAdmin, auth_ip_budget
from app.modules.auth.services.legal import PUBLICATION_LOCK, current_publication, legal_view

router = APIRouter(tags=["legal"], dependencies=[Depends(auth_ip_budget)])


class PublishLegal(Input):
    version: LegalVersion
    terms_url: HttpUrl
    privacy_url: HttpUrl

    @field_validator("terms_url", "privacy_url")
    @classmethod
    def secure_url(cls, value: HttpUrl) -> HttpUrl:
        if value.scheme != "https" or value.username or value.password:
            raise ValueError("A public HTTPS document URL is required")
        return value


@router.get("/auth/legal")
async def read_legal(db: Database):
    return {"publication": legal_view(await current_publication(db))}


@router.post("/admin/legal-publications", status_code=201)
async def publish_legal(data: PublishLegal, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    await db.execute(text("select pg_advisory_xact_lock(:key)"), {"key": PUBLICATION_LOCK})
    if await db.get(LegalPublication, data.version):
        raise HTTPException(409, detail={"code": "LEGAL_VERSION_EXISTS"})
    publication = LegalPublication(version=data.version, terms_url=str(data.terms_url), privacy_url=str(data.privacy_url),
                                   published_at=now(), published_by=actor.id)
    db.add(publication)
    audit(db, "legal_publication_created", actor.id)
    return legal_view(publication)

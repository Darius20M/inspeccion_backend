"""Lo que el cliente ve de la empresa: nombre, descripción, logo, portada y fotos del local."""
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer
from starlette.concurrency import run_in_threadpool

from app.core.security import now
from app.modules.auth.repositories.authentication import audit
from app.modules.companies.models.company import Company
from app.modules.companies.models.workspace import CompanyImage
from app.modules.companies.schemas.workspace import ImageInput, ImageView, PublicPageInput, PublicPageView
from app.modules.companies.services.company import company_access
from app.modules.providers.models.provider import Provider
from app.modules.storage.services.profile_photo import sanitize_image

MAX_PHOTOS = 8
SIZES = {"logo": 512, "cover": 1600, "photo": 1400}


def image_view(image_id: UUID) -> ImageView:
    return ImageView(id=image_id, url=f"/company-images/{image_id}")


async def company_images(db: AsyncSession, company_id: UUID) -> dict:
    result: dict = {"logo": None, "cover": None, "photos": []}
    rows = await db.execute(select(CompanyImage.id, CompanyImage.kind).where(CompanyImage.company_id == company_id)
                            .order_by(CompanyImage.created_at, CompanyImage.id))
    for image_id, kind in rows:
        if kind == "photo":
            result["photos"].append(image_view(image_id))
        else:
            result[kind] = image_view(image_id)
    return result


async def company_provider(db: AsyncSession, company_id: UUID, *, lock: bool = False) -> Provider:
    query = select(Provider).where(Provider.company_id == company_id)
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, detail={"code": "PROVIDER_NOT_FOUND"})
    return row


async def public_page(db: AsyncSession, company_id: UUID) -> PublicPageView:
    from app.modules.providers.services.public_profile import public_profile

    provider = await company_provider(db, company_id)
    company = await db.get_one(Company, company_id)
    profile = await public_profile(db, provider)
    return PublicPageView(
        provider_id=provider.id, display_name=provider.display_name, description=company.description or "",
        **await company_images(db, company_id), rating=profile.rating, rating_count=profile.rating_count,
        completed_inspections=profile.completed_inspections,
    )


async def save_public_page(db: AsyncSession, company_id: UUID, actor_id: UUID, data: PublicPageInput) -> None:
    company, _ = await company_access(db, company_id, actor_id, permission="business", lock=True)
    provider = await company_provider(db, company_id, lock=True)
    provider.display_name = data.display_name
    company.description = data.description or None
    audit(db, "company_public_page_updated", actor_id, company_id)


async def add_image(db: AsyncSession, company_id: UUID, actor_id: UUID, data: ImageInput) -> ImageView:
    picture = await run_in_threadpool(sanitize_image, data.data, "COMPANY_IMAGE_INVALID", size=SIZES[data.kind])
    await company_access(db, company_id, actor_id, permission="business", lock=True)
    same = select(CompanyImage).where(CompanyImage.company_id == company_id, CompanyImage.kind == data.kind)
    if data.kind != "photo":
        for previous in await db.scalars(same):
            await db.delete(previous)
    elif await db.scalar(select(func.count()).select_from(same.subquery())) >= MAX_PHOTOS:
        raise HTTPException(409, detail={"code": "COMPANY_PHOTO_LIMIT"})
    image = CompanyImage(company_id=company_id, kind=data.kind, data=picture, created_at=now())
    db.add(image)
    await db.flush()
    audit(db, "company_image_added", actor_id, image.id)
    return image_view(image.id)


async def remove_image(db: AsyncSession, company_id: UUID, actor_id: UUID, image_id: UUID) -> None:
    await company_access(db, company_id, actor_id, permission="business", lock=True)
    image = await db.get(CompanyImage, image_id)
    if image is not None and image.company_id == company_id:
        await db.delete(image)
        audit(db, "company_image_removed", actor_id, image_id)


async def image_bytes(db: AsyncSession, image_id: UUID) -> bytes:
    image = await db.scalar(select(CompanyImage).options(undefer(CompanyImage.data)).join(Company).where(
        CompanyImage.id == image_id, Company.status == "approved"))
    if image is None:
        raise HTTPException(404, detail={"code": "COMPANY_IMAGE_NOT_FOUND"})
    return image.data

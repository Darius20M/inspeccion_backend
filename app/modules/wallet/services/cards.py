"""Issuing, retiring and keeping up to date the cards that customers and providers carry in their phone."""
from datetime import timedelta
from logging import getLogger
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.security import now
from app.integrations.wallet import apple, google
from app.modules.auth.repositories.authentication import audit
from app.modules.bookings.models.booking import Booking
from app.modules.companies.services.company import company_access
from app.modules.inspections.models.inspection import Inspection
from app.modules.inspections.models.report import InspectionReport
from app.modules.inspections.services.care import TOKEN_PATTERN, token_hash
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.providers.models.provider import Provider
from app.modules.providers.services.provider import get_public_provider, manage_provider
from app.modules.wallet.models.wallet import WalletDevice, WalletPass
from app.modules.wallet.schemas.wallet import IssuedWalletPass, WalletOverview, WalletPassInput, WalletPassView
from app.modules.wallet.services import documents
from app.modules.wallet.services.content import Content, card_content, current_report, vehicle_rows
from app.modules.wallet.services.tokens import download_query, qr_token

CHECK_INTERVAL = timedelta(minutes=10)
RETRY_INTERVAL = timedelta(minutes=5)


def missing(code: str = "WALLET_PASS_NOT_FOUND", status: int = 404) -> HTTPException:
    return HTTPException(status, detail={"code": code})


async def view(db: AsyncSession, card: WalletPass) -> WalletPassView:
    if card.kind == "vehicle":
        rows = select(Inspection.booking_id).where(Inspection.id == card.inspection_id)
        if card.vin:
            rows = vehicle_rows(card.owner_id).where(Inspection.vin == card.vin).order_by(None).with_only_columns(Booking.id)
        return WalletPassView(id=card.id, kind="vehicle", booking_ids=list(await db.scalars(rows)))
    provider = await db.get(Provider, card.provider_id)
    return WalletPassView(id=card.id, kind="company" if provider.company_id else "evaluator", company_id=provider.company_id)


async def overview(db: AsyncSession, user_id: UUID) -> WalletOverview:
    companies = select(CompanyMembership.company_id).where(CompanyMembership.user_id == user_id, CompanyMembership.active.is_(True))
    managed = select(Provider.id).where(or_(Provider.evaluator_id == user_id, Provider.company_id.in_(companies)))
    cards = (await db.scalars(select(WalletPass).where(WalletPass.revoked_at.is_(None), or_(
        (WalletPass.kind == "vehicle") & (WalletPass.owner_id == user_id), WalletPass.provider_id.in_(managed),
    )).order_by(WalletPass.created_at))).all()
    return WalletOverview(apple=apple.apple_ready(), google=google.google_ready(), passes=[await view(db, card) for card in cards])


async def subject(db: AsyncSession, user_id: UUID, data: WalletPassInput) -> dict:
    if data.kind == "vehicle":
        inspection = (await db.execute(vehicle_rows(user_id).where(Booking.id == data.booking_id))).scalars().first()
        if inspection is None:
            raise missing("INSPECTION_NOT_FOUND")
        return {"kind": "vehicle", "inspection_id": inspection.id, "vin": inspection.vin}
    if data.kind == "company":
        await company_access(db, data.company_id, user_id, permission="business")
        provider_id = await db.scalar(select(Provider.id).where(Provider.company_id == data.company_id))
    else:
        provider_id = await db.scalar(select(Provider.id).where(Provider.evaluator_id == user_id))
    if provider_id is None:
        raise missing("PROVIDER_NOT_FOUND")
    await get_public_provider(db, provider_id)
    return {"kind": "provider", "provider_id": provider_id}


async def issue(db: AsyncSession, user_id: UUID, data: WalletPassInput) -> IssuedWalletPass:
    """The card of this subject, always the same one, with fresh links to add it."""
    if not apple.apple_ready() and not google.google_ready():
        raise missing("WALLET_UNAVAILABLE", 503)
    values = await subject(db, user_id, data)
    card_id, timestamp = uuid4(), now()
    created = await db.scalar(insert(WalletPass).values(
        id=card_id, owner_id=user_id, token_hash=token_hash(qr_token(card_id)), created_at=timestamp, updated_at=timestamp, **values,
    ).on_conflict_do_nothing().returning(WalletPass.id))
    query = select(WalletPass).where(WalletPass.revoked_at.is_(None))
    if created:
        query = query.where(WalletPass.id == created)
    elif values.get("vin"):
        query = query.where(WalletPass.owner_id == user_id, WalletPass.vin == values["vin"])
    elif data.kind == "vehicle":
        query = query.where(WalletPass.owner_id == user_id, WalletPass.inspection_id == values["inspection_id"])
    else:
        query = query.where(WalletPass.provider_id == values["provider_id"])
    card = await db.scalar(query.with_for_update())
    if card is None:
        raise missing()
    content = await card_content(db, card)
    if content.retired:
        raise missing("INSPECTION_REPORT_PENDING" if card.kind == "vehicle" else "PROVIDER_NOT_FOUND", 409)
    await track(card, content)
    google_url = None
    if google.google_ready():
        body = documents.google_object(card.id, content)
        # Google downloads the banner while it saves the card, so the card must already be visible to others.
        await db.commit()
        try:
            await google.save(documents.google_class(content), body)
            google_url = google.save_url(body)
            await db.refresh(card, with_for_update=True)
            card.google_saved_at = card.google_saved_at or now()
        except google.GoogleWalletError as error:
            getLogger(__name__).warning("Google Wallet card was not saved (%s)", error)
            if not apple.apple_ready():
                raise missing("WALLET_UNAVAILABLE", 503) from None
    if created:
        audit(db, "wallet_pass_issued", user_id, card.id)
    apple_url = documents.api_url(f"/passes/{card.id}.pkpass?{download_query(card.id)}") if apple.apple_ready() else None
    return IssuedWalletPass(card=await view(db, card), apple_url=apple_url, google_url=google_url)


async def track(card: WalletPass, content: Content) -> bool:
    """Notes the content the phones should show. True when it changed."""
    timestamp, digest = now(), content.digest()
    card.checked_at = timestamp
    if card.content_hash == digest:
        return False
    first = card.content_hash is None
    card.content_hash, card.updated_at = digest, timestamp
    if first:
        card.delivered_at = timestamp
    return True


async def retire_card(db: AsyncSession, user_id: UUID, card_id: UUID) -> None:
    card = await db.get(WalletPass, card_id, with_for_update=True)
    if card is None:
        raise missing()
    if card.kind == "vehicle":
        if card.owner_id != user_id:
            raise missing()
    else:
        await manage_provider(db, card.provider_id, user_id)
    if card.revoked_at is None:
        card.revoked_at = now()
        card.checked_at = None
        audit(db, "wallet_pass_revoked", user_id, card.id)


async def scanned_card(db: AsyncSession, token: str, kind: str | None = None) -> WalletPass | None:
    if not TOKEN_PATTERN.fullmatch(token):
        return None
    card = await db.scalar(select(WalletPass).where(WalletPass.token_hash == token_hash(token)))
    return card if card is not None and kind in (None, card.kind) else None


async def scanned_report(db: AsyncSession, token: str) -> tuple[Inspection, InspectionReport] | None:
    """The report behind the QR of a vehicle card; None when the token is of something else."""
    card = await scanned_card(db, token, "vehicle")
    if card is None:
        return None
    found = None if card.revoked_at else await current_report(db, card)
    if found is None:
        raise missing("REPORT_SHARE_REVOKED", 410)
    return found[0][0], found[1]


async def scanned_provider(db: AsyncSession, token: str) -> Provider:
    card = await scanned_card(db, token, "provider")
    if card is None:
        raise missing()
    if card.revoked_at:
        raise missing("WALLET_PASS_REVOKED", 410)
    try:
        return await get_public_provider(db, card.provider_id)
    except HTTPException:
        raise missing("WALLET_PASS_REVOKED", 410) from None


async def apple_file(db: AsyncSession, card: WalletPass) -> bytes:
    content = await card_content(db, card)
    images = await run_in_threadpool(documents.apple_images, content)
    return await run_in_threadpool(apple.package, documents.apple_document(card, content), images)


async def refresh_wallet_pass(db: AsyncSession) -> bool:
    """Looks at one card whose turn has come: a new report, a due date or a suspended provider change it."""
    if not apple.apple_ready() and not google.google_ready():
        return False
    card = await db.scalar(select(WalletPass).where(
        or_(WalletPass.checked_at.is_(None), WalletPass.checked_at <= now() - CHECK_INTERVAL),
        or_(WalletPass.revoked_at.is_(None), WalletPass.checked_at.is_(None)),
    ).order_by(WalletPass.checked_at.asc().nulls_first()).limit(1).with_for_update(skip_locked=True))
    if card is None:
        return False
    await track(card, await card_content(db, card))
    return True


async def deliver_wallet_pass(db: AsyncSession) -> bool:
    """Sends one change, already saved, to the phones that hold the card."""
    if not apple.apple_ready() and not google.google_ready():
        return False
    timestamp = now()
    card = await db.scalar(select(WalletPass).where(
        WalletPass.content_hash.is_not(None), or_(WalletPass.delivered_at.is_(None), WalletPass.delivered_at < WalletPass.updated_at),
        or_(WalletPass.deliver_after.is_(None), WalletPass.deliver_after <= timestamp),
    ).order_by(WalletPass.updated_at).limit(1).with_for_update(skip_locked=True))
    if card is None:
        return False
    try:
        if google.google_ready() and card.google_saved_at:
            content = await card_content(db, card)
            await google.save(documents.google_class(content), documents.google_object(card.id, content))
        if apple.apple_ready():
            tokens = list(await db.scalars(select(WalletDevice.push_token).where(WalletDevice.pass_id == card.id).distinct()))
            gone = await apple.notify(tokens) if tokens else set()
            if gone:
                await db.execute(delete(WalletDevice).where(WalletDevice.push_token.in_(gone)))
    except (httpx.HTTPError, google.GoogleWalletError, OSError) as error:
        getLogger(__name__).warning("Wallet card delivery failed (%s)", type(error).__name__)
        card.deliver_after = timestamp + RETRY_INTERVAL
        return True
    card.delivered_at, card.deliver_after = timestamp, None
    return True


async def register_device(db: AsyncSession, card: WalletPass, device_id: str, push_token: str) -> bool:
    known = await db.get(WalletDevice, (device_id, card.id))
    if known:
        known.push_token = push_token
        return False
    db.add(WalletDevice(device_id=device_id, pass_id=card.id, push_token=push_token, created_at=now()))
    return True


async def device_updates(db: AsyncSession, device_id: str, since: int | None) -> tuple[list[str], int] | None:
    changed = func.floor(func.extract("epoch", WalletPass.updated_at) * 1000)
    query = select(WalletPass.id, changed).join(WalletDevice, WalletDevice.pass_id == WalletPass.id).where(WalletDevice.device_id == device_id)
    if since is not None:
        query = query.where(changed > since)
    rows = (await db.execute(query)).all()
    return ([str(card_id) for card_id, _ in rows], int(max(at for _, at in rows))) if rows else None

"""What the platform tells people: announcements, the words of automatic notices and emails that never arrived."""
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import StrictBool, StringConstraints
from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from app.api.dependencies import Database
from app.core.config import get_settings
from app.core.security import cipher, now
from app.modules.auth.models.authentication import EmailOutbox
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.schemas.authentication import Input
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import PlatformAdmin, auth_ip_budget
from app.modules.companies.models.company import Company
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.memberships.models.membership import CompanyMembership
from app.modules.notifications.models.push import PushDelivery, PushDevice
from app.modules.notifications.services.push import COPY, TEXTS_KEY
from app.modules.platform.models import Announcement
from app.modules.platform.settings import save_setting, setting
from app.modules.users.models.user import User, UserRole

router = APIRouter(tags=["platform administration"], dependencies=[Depends(auth_ip_budget)])
Audience = Literal["everyone", "customers", "evaluators", "companies"]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=60)]
Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=180)]
BATCH = 1_000


class AnnouncementInput(Input):
    id: UUID
    title: Title
    body: Body
    audience: Audience
    push: StrictBool = True
    email: StrictBool = False


class Words(Input):
    title: Title
    body: Body


def reached(audience: str):
    """Active people of an audience."""
    people = select(User.id).where(User.active.is_(True), User.email_verified_at.is_not(None))
    if audience == "customers":
        return people.where(User.id.in_(select(UserRole.user_id).where(UserRole.role == "CUSTOMER", UserRole.status == "active")))
    if audience == "evaluators":
        return people.where(User.id.in_(select(EvaluatorProfile.user_id).where(EvaluatorProfile.status == "approved")))
    if audience == "companies":
        return people.where(User.id.in_(select(CompanyMembership.user_id).join(Company, Company.id == CompanyMembership.company_id).where(
            CompanyMembership.active.is_(True), CompanyMembership.role.in_(("OWNER", "ADMIN")), Company.status == "approved")))
    return people


def channels() -> dict:
    settings = get_settings()
    return {"push_enabled": bool(settings.expo_push_enabled and not settings.expo_push_evaluator_only),
            "email_enabled": bool(settings.mail_encryption_key and settings.smtp_host and settings.smtp_from)}


@router.get("/admin/control/messages/audience")
async def count_audience(db: Database, identity: PlatformAdmin, audience: Audience = "everyone"):
    people = reached(audience)
    return {**channels(), "people": await db.scalar(select(func.count()).select_from(people.subquery())),
            "devices": await db.scalar(select(func.count()).select_from(PushDevice).where(PushDevice.user_id.in_(people)))}


def announcement_view(row: Announcement, author: str | None) -> dict:
    return {"id": row.id, "title": row.title, "body": row.body, "audience": row.audience, "people": row.people,
            "devices": row.devices, "emails": row.emails, "author": author, "created_at": row.created_at}


@router.get("/admin/control/messages")
async def list_announcements(db: Database, identity: PlatformAdmin, offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
                             limit: Annotated[int, Query(ge=1, le=100)] = 20):
    rows = await db.execute(select(Announcement, User.full_name).outerjoin(User, User.id == Announcement.created_by)
                            .order_by(Announcement.created_at.desc(), Announcement.id).offset(offset).limit(limit))
    return {"total": await db.scalar(select(func.count()).select_from(Announcement)),
            "items": [announcement_view(row, author) for row, author in rows]}


@router.post("/admin/control/messages", status_code=201)
async def send_announcement(data: AnnouncementInput, db: Database, identity: PlatformAdmin):
    actor = await confirm_current_session(db, identity)
    prior = await db.get(Announcement, data.id)
    if prior:
        # The answer of the first attempt got lost. Nobody receives it twice.
        return announcement_view(prior, actor.full_name)
    ready, timestamp = channels(), now()
    if not (data.push and ready["push_enabled"]) and not (data.email and ready["email_enabled"]):
        raise HTTPException(409, detail={"code": "MESSAGE_CHANNEL_UNAVAILABLE"})
    people = reached(data.audience)
    devices: list = []
    if data.push and ready["push_enabled"]:
        # Spread in time so a notice about an appointment does not wait behind thousands of these.
        devices = [{"token": token, "user_id": user_id, "event_key": f"announcement:{data.id}", "kind": "announcement", "target_id": data.id,
                    "expires_at": timestamp + timedelta(hours=24), "next_attempt": timestamp + timedelta(milliseconds=200 * index), "attempts": 0}
                   for index, (token, user_id) in enumerate(await db.execute(
                       select(PushDevice.token, PushDevice.user_id).where(PushDevice.user_id.in_(people)).order_by(PushDevice.token)))]
    emails: list = []
    if data.email and ready["email_enabled"]:
        body = cipher("mail_encryption_key").encrypt(f"{data.body}\n\nEquipo de CHEQUEAO".encode()).decode()
        emails = [{"recipient": email, "subject": data.title, "encrypted_body": body, "expires_at": timestamp + timedelta(days=3),
                   "next_attempt_at": timestamp + timedelta(seconds=index)}
                  for index, email in enumerate(await db.scalars(select(User.email).where(User.id.in_(people)).order_by(User.id)))]
    row = Announcement(
        id=data.id, title=data.title, body=data.body, audience=data.audience, devices=len(devices), emails=len(emails),
        people=await db.scalar(select(func.count()).select_from(people.subquery())), created_by=actor.id, created_at=timestamp,
    )
    db.add(row)
    for model, rows in ((PushDelivery, devices), (EmailOutbox, emails)):
        for start in range(0, len(rows), BATCH):
            await db.execute(insert(model), rows[start:start + BATCH])
    audit(db, "message_sent", actor.id, data.id)
    return announcement_view(row, actor.full_name)


def text_view(kind: str, edited: dict) -> dict:
    title, body = edited.get(kind) or COPY[kind]
    return {"kind": kind, "title": title, "body": body, "default_title": COPY[kind][0], "default_body": COPY[kind][1], "edited": kind in edited}


@router.get("/admin/control/messages/texts")
async def read_texts(db: Database, identity: PlatformAdmin):
    edited = await setting(db, TEXTS_KEY)
    return [text_view(kind, edited) for kind in COPY]


async def change_text(db: Database, identity: PlatformAdmin, kind: str, words: list[str] | None) -> dict:
    if kind not in COPY:
        raise HTTPException(404, detail={"code": "MESSAGE_TEXT_NOT_FOUND"})
    actor = await confirm_current_session(db, identity)
    edited = {key: value for key, value in (await setting(db, TEXTS_KEY)).items() if key != kind}
    if words and tuple(words) != COPY[kind]:
        edited[kind] = words
    await save_setting(db, TEXTS_KEY, edited)
    audit(db, "message_text_updated", actor.id)
    return text_view(kind, edited)


@router.put("/admin/control/messages/texts/{kind}")
async def update_text(kind: str, data: Words, db: Database, identity: PlatformAdmin):
    return await change_text(db, identity, kind, [data.title, data.body])


@router.delete("/admin/control/messages/texts/{kind}")
async def restore_text(kind: str, db: Database, identity: PlatformAdmin):
    return await change_text(db, identity, kind, None)


@router.get("/admin/control/messages/emails")
async def list_emails(
    db: Database, identity: PlatformAdmin, state: Literal["failed", "waiting", "sent"] = "failed",
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    """The body never leaves the server: it may hold a code. A failed one has to be asked for again."""
    lost = or_(EmailOutbox.expires_at <= now(), EmailOutbox.encrypted_body.is_(None))
    states = {"sent": EmailOutbox.delivered_at.is_not(None), "failed": and_(EmailOutbox.delivered_at.is_(None), lost),
              "waiting": and_(EmailOutbox.delivered_at.is_(None), ~lost)}
    counts = {key: await db.scalar(select(func.count()).select_from(EmailOutbox).where(value)) for key, value in states.items()}
    rows = await db.execute(select(EmailOutbox, User.id, User.full_name).outerjoin(User, User.email == EmailOutbox.recipient)
                            .where(states[state]).order_by(EmailOutbox.expires_at.desc(), EmailOutbox.id).offset(offset).limit(limit))
    return {"total": counts[state], "counts": counts, **channels(), "items": [{
        "id": row.id, "recipient": row.recipient, "user_id": user_id, "person": name, "subject": row.subject, "attempts": row.attempts,
        "expires_at": row.expires_at, "delivered_at": row.delivered_at,
    } for row, user_id, name in rows]}

import re

import phonenumbers
from fastapi import HTTPException
from sqlalchemy import func, select, union_all
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.users.models.user import CustomerProfile, User


def normalize_phone(value: str, *, legacy: bool = False) -> str:
    value = value.strip()
    if not re.fullmatch(r"\+?[0-9(). -]{7,32}", value):
        raise ValueError("Invalid telephone number")
    if value.startswith("00"):
        value = "+" + value[2:]
    try:
        parsed = phonenumbers.parse(value, "DO")
    except phonenumbers.NumberParseException:
        raise ValueError("Invalid telephone number") from None
    check = phonenumbers.is_possible_number if legacy else phonenumbers.is_valid_number
    if not check(parsed):
        raise ValueError("Invalid telephone number")
    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


async def reject_legacy_phone_conflict(db: AsyncSession, phone: str, user: User | None = None) -> None:
    forms = [phone, "00" + phone[1:]]
    if phone.startswith(("+1809", "+1829", "+1849")):
        forms.extend((phone[1:], phone[2:]))
    legacy = union_all(
        select(CustomerProfile.user_id, CustomerProfile.phone),
        select(EvaluatorProfile.user_id, EvaluatorProfile.personal_details["phone"].as_string()),
    ).subquery()
    query = select(legacy.c.user_id).join(User, User.id == legacy.c.user_id).where(
        User.phone.is_(None),
        func.regexp_replace(func.btrim(legacy.c.phone), "[ ().-]", "", "g").in_(forms),
    )
    if user is not None:
        query = query.where(User.id != user.id)
    if await db.scalar(query.limit(1)):
        raise HTTPException(409, detail={"code": "PHONE_ALREADY_USED"})


async def set_contact_phone(db: AsyncSession, user: User, value: str | None) -> None:
    try:
        phone = normalize_phone(value, legacy=True) if value else None
    except ValueError:
        raise HTTPException(422, detail={"code": "INVALID_PHONE"}) from None
    if phone:
        await reject_legacy_phone_conflict(db, phone, user)
    user.phone = phone
    try:
        await db.flush()
    except IntegrityError as error:
        if getattr(getattr(error.orig, "diag", None), "constraint_name", None) != "uq_users_phone":
            raise
        raise HTTPException(409, detail={"code": "PHONE_ALREADY_USED"}) from None
    customer = await db.get(CustomerProfile, user.id)
    if customer:
        customer.phone = None
    evaluator = await db.get(EvaluatorProfile, user.id)
    if evaluator and evaluator.personal_details and "phone" in evaluator.personal_details:
        evaluator.personal_details = {key: value for key, value in evaluator.personal_details.items() if key != "phone"}

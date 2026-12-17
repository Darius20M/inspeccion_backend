import asyncio
import re
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, StringConstraints, field_validator

from app.api.dependencies import Database
from app.modules.auth.repositories.authentication import audit
from app.modules.auth.schemas.authentication import Input
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.pricing.services.quote import require_customer
from app.modules.storage.services.profile_photo import MAX_PROFILE_PHOTO_LENGTH, sanitize_profile_photo
from app.modules.users.models.user import CustomerProfile, User
from app.modules.users.phone import set_contact_phone

router = APIRouter(prefix="/customer/profile", tags=["customer profile"], dependencies=[Depends(auth_ip_budget)])


class ProfileInput(Input):
    full_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    phone: Annotated[str, StringConstraints(strip_whitespace=True, max_length=25)] | None = None
    city: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] | None = None
    photo: Annotated[str, StringConstraints(min_length=1, max_length=MAX_PROFILE_PHOTO_LENGTH)] | None = None

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str | None) -> str | None:
        if not value:
            return None
        if not re.fullmatch(r"\+?[0-9(). -]+", value) or not 7 <= sum(character.isdecimal() for character in value) <= 15:
            raise ValueError("Invalid telephone number")
        return value


class ProfileView(BaseModel):
    full_name: str
    phone: str | None
    city: str | None
    photo: str | None


def view(user: User, details: CustomerProfile | None) -> ProfileView:
    return ProfileView(full_name=user.full_name, phone=user.phone or (details.phone if details else None),
                       city=details.city if details else None, photo=details.photo if details else None)


@router.get("", response_model=ProfileView)
async def read_profile(db: Database, identity: CurrentUser):
    await require_customer(db, identity.user.id)
    return view(identity.user, await db.get(CustomerProfile, identity.user.id))


@router.put("", response_model=ProfileView)
async def save_profile(data: ProfileInput, db: Database, identity: CurrentUser):
    await require_customer(db, identity.user.id)
    photo = (await asyncio.to_thread(sanitize_profile_photo, data.photo, "CUSTOMER_PROFILE_PHOTO_INVALID")
             if data.photo is not None else None)
    user = await confirm_current_session(db, identity)
    details = await db.get(CustomerProfile, user.id)
    if details is None:
        details = CustomerProfile(user_id=user.id)
        db.add(details)
    user.full_name = data.full_name
    if "phone" in data.model_fields_set and data.phone != view(user, details).phone:
        await set_contact_phone(db, user, data.phone)
    details.city = data.city or None
    if "photo" in data.model_fields_set:
        details.photo = photo
    audit(db, "customer_profile_updated", user.id)
    return view(user, details)

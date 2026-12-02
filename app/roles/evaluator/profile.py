from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from io import BytesIO
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from PIL import Image
from pydantic import BaseModel, StringConstraints

from app.api.dependencies import Database
from app.modules.auth.schemas.authentication import Input
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.evaluators.models.evaluator import EvaluatorProfile

router = APIRouter(prefix="/evaluator/profile", tags=["evaluator profile"], dependencies=[Depends(auth_ip_budget)])


class PersonalDetails(Input):
    full_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
    phone: Annotated[str, StringConstraints(strip_whitespace=True, max_length=25)] = ""
    city: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""
    address: Annotated[str, StringConstraints(strip_whitespace=True, max_length=160)] = ""
    bio: Annotated[str, StringConstraints(strip_whitespace=True, max_length=280)] = ""
    photo: Annotated[str, StringConstraints(max_length=1_000_000)] | None = None


class ProfileResponse(BaseModel):
    details: PersonalDetails | None


def avatar(source: str) -> str:
    try:
        raw = b64decode(source, validate=True)
        with Image.open(BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as image:
            if image.width * image.height > 20_000_000:
                raise ValueError("Image too large")
            image.thumbnail((512, 512))
            png_or_jpeg = BytesIO()
            image.convert("RGB").save(png_or_jpeg, format="JPEG", quality=80)
        return b64encode(png_or_jpeg.getvalue()).decode("ascii")
    except (Base64Error, OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(422, detail={"code": "EVALUATOR_PROFILE_PHOTO_INVALID"}) from None


async def profile(db: Database, user_id: UUID, *, lock: bool = False) -> EvaluatorProfile:
    row = await db.get(EvaluatorProfile, user_id, with_for_update=lock)
    if row is None or row.status != "approved":
        raise HTTPException(403, detail={"code": "APPROVED_EVALUATOR_REQUIRED"})
    return row


@router.get("", response_model=ProfileResponse, response_model_exclude_unset=True)
async def read_profile(db: Database, identity: CurrentUser):
    row = await profile(db, identity.user.id)
    return {"details": row.personal_details}


@router.put("", response_model=PersonalDetails, response_model_exclude_unset=True)
async def save_profile(data: PersonalDetails, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    row = await profile(db, user.id, lock=True)
    details = data.model_dump(exclude={"photo"})
    if "photo" in data.model_fields_set:
        details["photo"] = avatar(data.photo) if data.photo is not None else None
    row.personal_details = {**(row.personal_details or {}), **details}
    return row.personal_details

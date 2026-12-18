import asyncio
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.api.dependencies import Database
from app.modules.auth.schemas.authentication import Input
from app.modules.auth.services.authentication import confirm_current_session
from app.modules.auth.services.authorization import CurrentUser, auth_ip_budget
from app.modules.evaluators.models.evaluator import EvaluatorProfile
from app.modules.storage.services.profile_photo import MAX_PROFILE_PHOTO_LENGTH, sanitize_profile_photo
from app.modules.users.phone import set_contact_phone

router = APIRouter(prefix="/evaluator/profile", tags=["evaluator profile"], dependencies=[Depends(auth_ip_budget)])


class PersonalDetails(Input):
    full_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
    phone: Annotated[str, StringConstraints(strip_whitespace=True, max_length=25)] = ""
    city: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""
    address: Annotated[str, StringConstraints(strip_whitespace=True, max_length=160)] = ""
    bio: Annotated[str, StringConstraints(strip_whitespace=True, max_length=280)] = ""
    service_languages: Annotated[list[Literal["es", "en", "fr", "ht", "pt"]], Field(max_length=5)] = Field(default_factory=list)
    experience_years: Annotated[int, Field(ge=0, le=80, strict=True)] | None = None
    photo: Annotated[str, StringConstraints(max_length=MAX_PROFILE_PHOTO_LENGTH)] | None = None


class ProfileResponse(BaseModel):
    details: PersonalDetails | None


Shortcut = Literal["agenda", "earnings", "inspections", "search", "notifications", "profile", "bank", "coverage", "settings"]
DEFAULT_SHORTCUTS: list[Shortcut] = ["agenda", "earnings", "inspections"]
SHORTCUTS_KEY = "workspace_shortcuts"


class WorkspaceShortcuts(Input):
    shortcuts: Annotated[list[Shortcut], Field(max_length=9)]

    @field_validator("shortcuts")
    @classmethod
    def unique_shortcuts(cls, value: list[Shortcut]) -> list[Shortcut]:
        if len(set(value)) != len(value):
            raise ValueError("Workspace shortcuts must be unique")
        return value


def personal_details(row: EvaluatorProfile, phone: str | None) -> dict | None:
    details = {key: value for key, value in (row.personal_details or {}).items() if key != SHORTCUTS_KEY}
    if details:
        details["phone"] = phone or details.get("phone", "")
    return details or None


async def profile(db: Database, user_id: UUID, *, lock: bool = False) -> EvaluatorProfile:
    row = await db.get(EvaluatorProfile, user_id, with_for_update=lock)
    if row is None or row.status != "approved":
        raise HTTPException(403, detail={"code": "APPROVED_EVALUATOR_REQUIRED"})
    return row


@router.get("", response_model=ProfileResponse, response_model_exclude_unset=True)
async def read_profile(db: Database, identity: CurrentUser):
    row = await profile(db, identity.user.id)
    return {"details": personal_details(row, identity.user.phone)}


@router.put("", response_model=PersonalDetails, response_model_exclude_unset=True)
async def save_profile(data: PersonalDetails, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    row = await profile(db, user.id, lock=True)
    previous = personal_details(row, user.phone)
    details = data.model_dump(exclude={"phone", "photo"})
    stored_phone = user.phone or (previous or {}).get("phone", "")
    if "phone" in data.model_fields_set and data.phone != stored_phone:
        await set_contact_phone(db, user, data.phone)
    for field in ("service_languages", "experience_years"):
        if field not in data.model_fields_set:
            details.pop(field)
    if "service_languages" in details:
        details["service_languages"] = list(dict.fromkeys(details["service_languages"]))
    if "photo" in data.model_fields_set:
        details["photo"] = (await asyncio.to_thread(sanitize_profile_photo, data.photo, "EVALUATOR_PROFILE_PHOTO_INVALID")
                            if data.photo is not None else None)
    row.personal_details = {**(row.personal_details or {}), **details}
    return personal_details(row, user.phone)


@router.get("/workspace", response_model=WorkspaceShortcuts)
async def read_workspace(db: Database, identity: CurrentUser):
    row = await profile(db, identity.user.id)
    return {"shortcuts": (row.personal_details or {}).get(SHORTCUTS_KEY, DEFAULT_SHORTCUTS)}


@router.put("/workspace", response_model=WorkspaceShortcuts)
async def save_workspace(data: WorkspaceShortcuts, db: Database, identity: CurrentUser):
    user = await confirm_current_session(db, identity)
    row = await profile(db, user.id, lock=True)
    row.personal_details = {**(row.personal_details or {}), SHORTCUTS_KEY: data.shortcuts}
    return data

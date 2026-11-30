from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr

from app.modules.auth.schemas.authentication import Input, Opaque


InvitationRole = Literal["ADMIN", "EVALUATOR"]
InvitationState = Literal["pending", "accepted", "expired", "revoked", "superseded", "closed"]


class InvitationInput(Input):
    email: EmailStr
    role: InvitationRole


class InvitationView(BaseModel):
    id: UUID
    email: str
    role: InvitationRole
    status: InvitationState
    expires_at: datetime
    closed_at: datetime | None


class MemberView(BaseModel):
    user_id: UUID
    full_name: str
    email: str
    role: Literal["OWNER", "ADMIN", "EVALUATOR"]
    active: bool
    account_active: bool
    evaluator_status: str | None


class AcceptInvitation(Input):
    invitation_token: Opaque


class MembershipStatus(Input):
    active: bool


class Review(Input):
    status: Literal["approved", "rejected", "suspended"]


class AccountStatus(Input):
    active: bool

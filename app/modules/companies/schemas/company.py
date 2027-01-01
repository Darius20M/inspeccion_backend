from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, model_validator

from app.modules.auth.schemas.authentication import Input, Opaque, Reason
from app.modules.memberships.permissions import Permission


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
    permissions: list[Permission] = []


class AcceptInvitation(Input):
    invitation_token: Opaque


class MembershipStatus(Input):
    active: bool


class Review(Input):
    status: Literal["approved", "rejected", "suspended"]
    reason: Reason | None = None

    @model_validator(mode="after")
    def explain_suspension(self):
        if self.status == "suspended" and self.reason is None:
            raise ValueError("A suspension needs a reason")
        return self


class AccountStatus(Input):
    active: bool
    reason: Reason | None = None

    @model_validator(mode="after")
    def explain_suspension(self):
        if not self.active and self.reason is None:
            raise ValueError("A suspension needs a reason")
        return self

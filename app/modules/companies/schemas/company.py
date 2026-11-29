from typing import Literal

from pydantic import EmailStr

from app.modules.auth.schemas.authentication import Input, Opaque


class InvitationInput(Input):
    email: EmailStr
    role: Literal["ADMIN", "EVALUATOR"]


class AcceptInvitation(Input):
    invitation_token: Opaque


class MembershipStatus(Input):
    active: bool


class Review(Input):
    status: Literal["approved", "rejected", "suspended"]


class AccountStatus(Input):
    active: bool

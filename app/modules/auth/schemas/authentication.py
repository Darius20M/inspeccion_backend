from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel, ConfigDict, EmailStr, Field, StringConstraints, ValidationInfo, field_validator, model_validator,
)

from app.modules.users.phone import normalize_phone

Password = Annotated[str, StringConstraints(min_length=8, max_length=128)]
ExistingPassword = Annotated[str, StringConstraints(min_length=1, max_length=128)]
OTP = Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")]
Opaque = Annotated[str, StringConstraints(min_length=32, max_length=160)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=250)]
Client = Literal["web", "mobile"]
LegalVersion = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}$")]
Method = Literal["email", "totp"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class CompanyRegistration(Input):
    legal_name: Label
    brand_name: Label
    country_code: Annotated[str, StringConstraints(to_upper=True, pattern=r"^[A-Za-z]{2}$")]


class EmailInput(Input):
    email: EmailStr


class PasswordPair(Input):
    password1: Password
    password2: Password

    @field_validator("password2")
    @classmethod
    def passwords_match(cls, confirmation: str, info: ValidationInfo) -> str:
        if "password1" in info.data and confirmation != info.data["password1"]:
            raise ValueError("Passwords must match")
        return confirmation


class Register(EmailInput, PasswordPair):
    full_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    phone: Annotated[str, StringConstraints(max_length=32)]
    account_type: Literal["customer", "evaluator", "company"]
    company: CompanyRegistration | None = None
    legal_version: LegalVersion | None = None

    @field_validator("phone")
    @classmethod
    def format_phone(cls, value: str) -> str:
        return normalize_phone(value)

    @model_validator(mode="after")
    def check_registration(self):
        if (self.account_type == "company") != (self.company is not None):
            raise ValueError("Company details must match the account type")
        return self


class Login(EmailInput):
    password: ExistingPassword
    client: Client = "web"


class EmailCode(EmailInput):
    code: OTP


class VerifyEmail(EmailCode):
    password: ExistingPassword


class ResetPassword(EmailCode, PasswordPair):
    pass


class ChangePassword(PasswordPair):
    current_password: ExistingPassword


class DeleteAccount(Input):
    password: ExistingPassword


class Refresh(Input):
    refresh_token: Opaque


class Setup(Input):
    current_password: ExistingPassword
    action: Literal["set_method", "disable", "recovery"] = "set_method"
    method: Method | None = None

    @model_validator(mode="after")
    def check_method(self):
        if (self.action == "set_method") != (self.method is not None):
            raise ValueError("Choose a method only when setting MFA")
        return self


class SetupToken(Input):
    setup_token: Opaque


class SetupProof(SetupToken):
    code: OTP


class Factor(Input):
    code: OTP | None = None
    recovery_code: Opaque | None = None

    @model_validator(mode="after")
    def check_factor(self):
        if (self.code is None) == (self.recovery_code is None):
            raise ValueError("Supply exactly one factor")
        return self


class SetupAuthorization(SetupToken, Factor):
    pass


class ChallengeToken(Input):
    challenge_token: Opaque


class ChallengeProof(ChallengeToken, Factor):
    pass


class RecoveryProof(ChallengeToken):
    recovery_code: Opaque


class Tokens(BaseModel):
    access_token: str
    token_type: Literal["bearer"]
    expires_in: int
    csrf_token: str | None = None
    refresh_token: str | None = None


class MfaChallenge(BaseModel):
    next_action: Literal["verify_login_otp", "verify_mfa"]
    challenge_token: str
    method: Method
    expires_in: int
    resend_after: int


class MfaStatus(BaseModel):
    enabled: bool
    method: Method | None


class MfaSetupProgress(BaseModel):
    next_action: Literal["verify_current_mfa", "verify_new_mfa"]
    method: Method
    setup_token: str
    provisioning_uri: str | None = None


class MfaSetupComplete(BaseModel):
    next_action: Literal["login"]
    mfa: MfaStatus
    recovery_codes: list[str] | None = None


class RoleView(BaseModel):
    role: Literal["CUSTOMER", "EVALUATOR", "PLATFORM_ADMIN"]
    status: Literal["active", "pending", "suspended", "rejected"]


class MembershipView(BaseModel):
    company_id: UUID
    role: Literal["OWNER", "ADMIN", "EVALUATOR"]
    active: bool
    company_status: Literal["pending", "approved", "rejected", "suspended"]
    permissions: list[str] = []


class Profile(BaseModel):
    id: UUID
    full_name: str
    email: str
    phone: str | None
    email_verified_at: datetime
    roles: list[RoleView]
    evaluator_status: Literal["pending", "approved", "rejected", "suspended"] | None
    evaluator_verification_required: bool
    memberships: list[MembershipView]
    mfa: MfaStatus

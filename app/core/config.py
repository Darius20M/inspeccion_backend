import os
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import EmailStr, Field, HttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BRAND_ASSETS = PROJECT_ROOT / "app" / "assets" / "brand"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file_encoding="utf-8", env_ignore_empty=True, hide_input_in_errors=True
    )

    app_env: Literal["dev", "qa", "prod"]
    db_host: str = Field(min_length=1)
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = Field(min_length=1)
    db_user: str = Field(min_length=1)
    db_password: SecretStr = Field(min_length=1)
    db_sslmode: Literal["disable", "require", "verify-ca", "verify-full"] = "verify-full"
    db_channel_binding: Literal["disable", "prefer", "require"] = "prefer"
    db_pool_size: int = Field(default=4, ge=1)
    db_max_overflow: int = Field(default=2, ge=0)
    db_pool_timeout: int = Field(default=5, ge=1)
    app_key: SecretStr | None = Field(default=None, min_length=32)
    jwt_secret: SecretStr | None = Field(default=None, min_length=48)
    otp_secret: SecretStr | None = Field(default=None, min_length=48)
    mail_encryption_key: SecretStr | None = None
    totp_encryption_key: SecretStr | None = None
    evaluator_document_encryption_key: SecretStr | None = None
    private_admin_user_id: UUID | None = None
    private_admin_gateway_key: SecretStr | None = Field(default=None, min_length=48)
    access_token_minutes: int = Field(default=15, ge=1, le=60)
    session_days: int = Field(default=7, ge=1, le=30)
    auth_allowed_origins: list[str] = Field(default_factory=list)
    login_email_limit: int = Field(default=5, ge=1)
    login_ip_limit: int = Field(default=30, ge=1)
    login_window_seconds: int = Field(default=900, ge=1)
    login_backoff_seconds: int = Field(default=2, ge=1, le=60)
    refresh_ip_limit: int = Field(default=120, ge=1)
    refresh_session_limit: int = Field(default=60, ge=1)
    auth_write_ip_limit: int = Field(default=60, ge=1)
    quote_ip_limit: int = Field(default=60, ge=1)
    estimate_ip_limit: int = Field(default=20, ge=1)
    quote_user_limit: int = Field(default=20, ge=1)
    estimate_user_limit: int = Field(default=8, ge=1)
    quote_ttl_minutes: int = Field(default=15, ge=1, le=60)
    quote_horizon_days: int = Field(default=180, ge=1, le=365)
    dispatch_window_minutes: int = Field(default=45, ge=1, le=180)
    invitation_ttl_minutes: int = Field(default=10, ge=1, le=60)
    proposal_ttl_minutes: int = Field(default=15, ge=1, le=60)
    payment_simulation_enabled: bool = False
    payment_simulation_immediate_enabled: bool = True
    scheduled_hosted_payment_enabled: bool = False
    cancellation_fees_test_enabled: bool = False
    cardnet_qa_enabled: bool = False
    cardnet_qa_public_origin: HttpUrl | None = None
    cardnet_qa_merchant: str = Field(default="349000000", pattern=r"^\d{9,15}$")
    cardnet_qa_terminal: str = Field(default="58585858", pattern=r"^\d{8}$")
    cardnet_qa_merchant_type: str = Field(default="7997", pattern=r"^\d{4}$")
    cardnet_qa_vault_public_key: SecretStr | None = None
    cardnet_qa_vault_private_key: SecretStr | None = None
    cardnet_qa_vault_encryption_key: SecretStr | None = None
    paypal_sandbox_enabled: bool = False
    paypal_sandbox_client_id: SecretStr | None = None
    paypal_sandbox_client_secret: SecretStr | None = None
    paypal_sandbox_public_origin: HttpUrl | None = None
    paypal_sandbox_web_origin: HttpUrl | None = None
    paypal_sandbox_dop_per_usd: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=6)
    dlocal_go_sandbox_enabled: bool = False
    dlocal_go_sandbox_api_key: SecretStr | None = None
    dlocal_go_sandbox_secret_key: SecretStr | None = None
    dlocal_go_smartfields_key: SecretStr | None = None
    dlocal_go_card_encryption_key: SecretStr | None = None
    dlocal_go_sandbox_public_origin: HttpUrl | None = None
    dlocal_go_sandbox_native_card_origin: HttpUrl | None = None
    dlocal_go_sandbox_web_origin: HttpUrl | None = None
    santo_domingo_home_suv_base_minor: int | None = Field(default=None, gt=0)
    mapbox_access_token: SecretStr | None = None
    maps_api_key: SecretStr | None = None
    maps_osrm_url: HttpUrl | None = None
    maps_timeout_seconds: int = Field(default=5, ge=1, le=15)
    realtime_test_requests_enabled: bool = False
    realtime_listen_enabled: bool = True
    realtime_snapshot_seconds: int = Field(default=10, ge=1, le=30)
    realtime_ticket_user_limit: int = Field(default=30, ge=1)
    realtime_lease_seconds: int = Field(default=75, ge=30, le=180)
    # Off until the workshops have their own space: nobody could answer a new request.
    workshop_quotes_enabled: bool = False
    expo_push_enabled: bool = False
    expo_push_evaluator_only: bool = False
    expo_push_access_token: SecretStr | None = None
    apns_bundle_id: str | None = None
    apns_team_id: str | None = None
    apns_key_id: str | None = None
    apns_private_key: SecretStr | None = None
    apns_sandbox: bool = False
    # Cards for Apple Wallet and Google Wallet. Each one turns on once its own data is complete.
    wallet_secret: SecretStr | None = Field(default=None, min_length=48)
    wallet_web_origin: HttpUrl | None = None
    wallet_api_origin: HttpUrl | None = None
    apple_wallet_pass_type_id: str | None = None
    apple_wallet_team_id: str | None = None
    apple_wallet_certificate: SecretStr | None = None
    apple_wallet_private_key: SecretStr | None = None
    apple_wallet_wwdr_certificate: SecretStr | None = None
    google_wallet_issuer_id: str | None = None
    google_wallet_service_account: str | None = None
    google_wallet_private_key: SecretStr | None = None
    social_callback_origin: HttpUrl | None = None
    social_web_return_url: HttpUrl | None = None
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    apple_client_id: str | None = None
    apple_team_id: str | None = None
    apple_key_id: str | None = None
    apple_private_key: SecretStr | None = None
    object_storage_endpoint: str | None = None
    object_storage_access_key: SecretStr | None = None
    object_storage_secret_key: SecretStr | None = None
    object_storage_bucket: str | None = None
    object_storage_region: str = "auto"
    storage_url_ttl_seconds: int = Field(default=300, ge=30, le=900)
    otp_minutes: int = Field(default=10, ge=1, le=30)
    otp_max_attempts: int = Field(default=5, ge=1, le=10)
    otp_resend_seconds: int = Field(default=60, ge=1)
    otp_email_limit: int = Field(default=5, ge=1)
    otp_ip_limit: int = Field(default=30, ge=1)
    mfa_challenge_seconds: int = Field(default=300, ge=30, le=900)
    mfa_setup_seconds: int = Field(default=600, ge=60, le=900)
    totp_issuer: str = "CHEQUEAO"
    email_transport: Literal["smtp", "brevo"] = "smtp"
    brevo_api_key: SecretStr | None = None
    brevo_sender_email: EmailStr | None = None
    brevo_sender_name: str = "CHEQUEAO"
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_security: Literal["starttls", "ssl"] = "starttls"
    smtp_from: str | None = None
    smtp_user: str | None = None
    smtp_password: SecretStr | None = None
    smtp_timeout: int = Field(default=10, ge=1, le=30)

    @property
    def wallet_ready(self) -> bool:
        origins = (self.wallet_web_origin, self.wallet_api_origin)
        return self.wallet_secret is not None and all(origin is not None and origin.scheme == "https" for origin in origins)

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.db_user,
            password=self.db_password.get_secret_value(),
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
            query={"sslmode": self.db_sslmode, "channel_binding": self.db_channel_binding},
        )


@lru_cache
def get_settings() -> Settings:
    app_env = os.getenv("APP_ENV", "dev")
    if app_env not in ("dev", "qa", "prod"):
        raise ValueError("APP_ENV debe ser dev, qa o prod")

    env_file = PROJECT_ROOT / f".env.{app_env}"
    env_files = (PROJECT_ROOT / ".env", env_file) if app_env == "dev" else (env_file,)
    return Settings(app_env=app_env, _env_file=env_files)

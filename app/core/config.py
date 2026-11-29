import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

PROJECT_ROOT = Path(__file__).resolve().parents[2]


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

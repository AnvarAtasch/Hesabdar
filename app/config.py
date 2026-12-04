from __future__ import annotations

from functools import cached_property
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    bot_token: str
    owner_tg_ids: str = ""  # comma separated Telegram user ids

    # Either a full DATABASE_URL, or the parts below (the URL is then built with proper
    # escaping, so any character is safe in the password).
    database_url: str = ""
    db_host: str = "postgres"
    db_port: int = 5432
    db_name: str = "nisye"
    db_user: str = "nisye_app"
    db_password: str = ""

    shop_name: str = "Rufat"
    timezone: str = "Asia/Baku"
    default_due_days: int = Field(30, ge=1, le=365)
    stale_days: int = Field(60, ge=1, le=3650)

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value

    @field_validator("owner_tg_ids")
    @classmethod
    def _numeric_ids(cls, value: str) -> str:
        for part in value.replace(" ", "").split(","):
            if part and not part.isdigit():
                raise ValueError(f"OWNER_TG_IDS must be numeric Telegram ids, got {part!r}")
        return value

    @model_validator(mode="after")
    def _build_url(self) -> "Settings":
        if not self.database_url:
            self.database_url = URL.create(
                "postgresql+asyncpg",
                username=self.db_user,
                password=self.db_password or None,
                host=self.db_host,
                port=self.db_port,
                database=self.db_name,
            ).render_as_string(hide_password=False)
        return self

    @cached_property
    def owner_ids(self) -> set[int]:
        return {int(x) for x in self.owner_tg_ids.replace(" ", "").split(",") if x}

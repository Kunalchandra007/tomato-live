import secrets

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)
    database_url: str = "postgresql+asyncpg://tomato:localonly@127.0.0.1:55432/tomato"
    redis_url: str = "redis://127.0.0.1:56379/0"
    jwt_secret: str = Field(default_factory=lambda: secrets.token_urlsafe(48))
    payment_webhook_secret: str = "whsec_aiopen_r2_test"
    enable_eval_endpoints: bool = False
    run_worker: bool = True
    offer_ttl_seconds: float = Field(30, gt=0)
    rider_offline_seconds: float = Field(60, gt=0)
    dispatch_radius_m: float = Field(5000, gt=0)
    admin_email: str | None = None
    admin_password: str | None = None
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    restaurant_wait_seconds: int = 300
    kitchen_seconds: int = 1200
    dispatch_wait_seconds: int = 30
    transit_seconds: int = 1800

    @field_validator("database_url")
    @classmethod
    def async_url(cls, url):
        if url.startswith(("postgres://", "postgresql://")):
            return "postgresql+asyncpg://" + url.split("://", 1)[1]
        return url


settings = Settings()

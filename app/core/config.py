import base64
import binascii
from functools import lru_cache
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_mode: str = "supabase"
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    app_public_url: str = "https://social-studio.example"
    mock_login_email: str = "demo@example.com"
    mock_login_password: SecretStr = SecretStr("dev-password-only")
    supabase_url: str = ""
    supabase_anon_key: SecretStr = SecretStr("")
    supabase_service_role_key: SecretStr = SecretStr("")
    token_encryption_key: SecretStr = SecretStr("")
    openai_api_key: SecretStr = SecretStr("")
    openai_model: str = "gpt-4o-mini"
    meta_app_id: str = ""
    meta_app_secret: SecretStr = SecretStr("")
    instagram_redirect_uri: str = "https://social-studio.example/api/oauth/callback/instagram"
    instagram_api_version: str = "v27.0"
    tiktok_client_key: str = ""
    tiktok_client_secret: SecretStr = SecretStr("")
    tiktok_redirect_uri: str = "https://social-studio.example/api/oauth/callback/tiktok"
    asset_bucket: str = "social-assets"
    max_upload_bytes: int = Field(default=500 * 1024 * 1024, gt=0)
    queue_lease_seconds: int = Field(default=300, gt=0)
    queue_max_attempts: int = Field(default=8, gt=0)
    enable_worker_http: bool = True
    log_level: str = "INFO"

    @model_validator(mode="after")
    def validate_production_settings(self):
        if self.app_env.lower() in {"prod", "production"} and self.app_mode != "supabase":
            raise ValueError("Production environment cannot run with APP_MODE=mock")
        if self.app_env.lower() in {"prod", "production"}:
            public_url = urlsplit(self.app_public_url)
            if (
                public_url.scheme != "https"
                or not public_url.netloc
                or public_url.path not in {"", "/"}
                or public_url.username
                or public_url.password
            ):
                raise ValueError("APP_PUBLIC_URL must be an HTTPS origin in production")
        if self.app_mode == "supabase":
            required_settings = [
                ("SUPABASE_URL", self.supabase_url),
                ("SUPABASE_ANON_KEY", self.supabase_anon_key.get_secret_value()),
                ("SUPABASE_SERVICE_ROLE_KEY", self.supabase_service_role_key.get_secret_value()),
                ("TOKEN_ENCRYPTION_KEY", self.token_encryption_key.get_secret_value()),
            ]
            if self.app_env.lower() in {"prod", "production"}:
                required_settings.append(
                    ("OPENAI_API_KEY", self.openai_api_key.get_secret_value())
                )
            missing = [name for name, value in required_settings if not value]
            if missing and self.app_env.lower() in {"prod", "production"}:
                raise ValueError(f"Required application settings are missing: {', '.join(missing)}")
            encoded_key = self.token_encryption_key.get_secret_value()
            if encoded_key:
                try:
                    encryption_key = base64.urlsafe_b64decode(encoded_key.encode("ascii"))
                except (ValueError, UnicodeEncodeError, binascii.Error) as exc:
                    raise ValueError("TOKEN_ENCRYPTION_KEY must be URL-safe base64") from exc
                if len(encryption_key) != 32:
                    raise ValueError("TOKEN_ENCRYPTION_KEY must decode to exactly 32 bytes")
        if self.app_mode not in {"mock", "supabase"}:
            raise ValueError("APP_MODE must be 'mock' or 'supabase'")
        return self

    @property
    def supabase_configured(self) -> bool:
        return all(
            (
                self.supabase_url,
                self.supabase_anon_key.get_secret_value(),
                self.supabase_service_role_key.get_secret_value(),
                self.token_encryption_key.get_secret_value(),
            )
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()

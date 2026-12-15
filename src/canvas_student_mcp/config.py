from pathlib import Path

from pydantic import HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    canvas_base_url: HttpUrl
    canvas_api_token: SecretStr
    canvas_timeout_seconds: float = 15.0
    canvas_max_concurrent: int = 2
    canvas_max_attempts: int = 3
    canvas_cache_dir: Path = Path.home() / ".cache" / "canvas-student-mcp"
    canvas_max_file_bytes: int = 25 * 1024 * 1024

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("canvas_api_token")
    @classmethod
    def token_must_not_be_blank(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("CANVAS_API_TOKEN cannot be empty.")
        return value

    @property
    def api_base_url(self) -> str:
        return f"{str(self.canvas_base_url).rstrip('/')}/api/v1"

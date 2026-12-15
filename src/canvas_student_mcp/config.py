from pydantic import HttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    canvas_base_url: HttpUrl
    canvas_api_token: SecretStr
    canvas_timeout_seconds: float = 15.0
    canvas_max_concurrent: int = 2
    canvas_max_attempts: int = 3

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def api_base_url(self) -> str:
        return f"{str(self.canvas_base_url).rstrip('/')}/api/v1"

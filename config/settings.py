from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = Field(default="postgresql://desk:desk@localhost:5432/desk")
    polygon_api_key: str = ""
    fmp_api_key: str = ""
    anthropic_api_key: str = ""
    openrouter_key: str = ""
    edgar_user_agent: str = "CatalystDesk research you@example.com"
    api_bearer_token: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    api_host: str = "127.0.0.1"
    api_port: int = 8000


@lru_cache
def get_settings() -> Settings:
    return Settings()

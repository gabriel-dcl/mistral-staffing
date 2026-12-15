from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    mistral_api_key: str = ""
    eval_judge_model: str = "mistral-large-latest"
    slack_bot_token: str = ""
    slack_app_token: str = ""
    slack_staffing_channel_id: str = ""
    slack_leadership_channel_id: str = ""
    database_path: str = "./data/staffing.db"
    app_env: str = "development"

    @property
    def slack_enabled(self) -> bool:
        return bool(self.slack_bot_token and self.slack_app_token)


@lru_cache
def get_settings() -> Settings:
    return Settings()

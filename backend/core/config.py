from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    mistral_api_key: str = ""
    mistral_domain_model: str = "mistral-5-flash"
    eval_judge_model: str = "mistral-large-latest"
    slack_bot_token: str = ""
    slack_app_token: str = ""
    slack_requests_channel: str = ""
    slack_sm_channel: str = ""
    slack_leadership_channel: str = ""
    slack_demo_mirror_channel: str = ""
    app_public_url: str = "http://127.0.0.1:5173"
    database_path: str = "./data/staffing.db"
    app_env: str = "development"

    @property
    def slack_enabled(self) -> bool:
        return bool(self.slack_bot_token and self.slack_app_token)


@lru_cache
def get_settings() -> Settings:
    return Settings()

import os
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


_IS_VERCEL = bool(os.environ.get("VERCEL"))
_ENV_FILE = str(Path(__file__).resolve().parent.parent / ".env")


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env file."""

    agent_name: str = "Alex"
    public_base_url: str = "http://localhost:8000"
    database_path: str = "/tmp/lighthouse_campaign.db" if _IS_VERCEL else "lighthouse_campaign.db"
    invites_dir: str = "/tmp/invites" if _IS_VERCEL else "invites"

    openai_api_key: str = ""
    openai_realtime_model: str = "gpt-4o-realtime-preview"
    openai_voice: str = "alloy"

    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    gemini_live_model: str = "models/gemini-2.0-flash-exp"

    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_api_key_sid: str = ""
    twilio_api_key_secret: str = ""
    twilio_phone_number: str = ""

    calendar_provider: str = "mock"
    sales_rep_timezone: str = "UTC"
    google_calendar_id: str = "primary"
    google_service_account_file: str = ""
    google_oauth_token_file: str = "token.json"
    google_delegated_user: str = ""

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
if _IS_VERCEL:
    if not os.path.isabs(settings.database_path):
        settings.database_path = os.path.join("/tmp", settings.database_path)
    if not os.path.isabs(settings.invites_dir):
        settings.invites_dir = os.path.join("/tmp", settings.invites_dir)

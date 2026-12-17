from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: str = "sqlite:///./upi_tracker.db"
    redis_url: str | None = None

    # How sign-in codes are sent. "none": nobody can sign in, so a server that was never
    # configured stays closed. "dev": no SMS. The code goes to the server log, and to the
    # app itself when the request comes from this computer. For development only.
    otp_provider: Literal["none", "dev"] = "none"

    # Voice assistant. "ollama" runs a local model: for development, not for real users.
    assistant_provider: Literal["claude", "ollama"] = "claude"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3.5:4b"
    anthropic_api_key: str | None = None  # unset: the SDK looks for an `ant auth login` sign-in
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: str = "low"  # voice answers are short; raise if quality drops
    sarvam_api_key: str | None = None
    sarvam_base_url: str = "https://api.sarvam.ai"
    sarvam_stt_model: str = "saarika:v2.5"
    sarvam_tts_model: str = "bulbul:v2"

    # Subscriptions (Razorpay)
    razorpay_key_id: str | None = None
    razorpay_key_secret: str | None = None
    razorpay_webhook_secret: str | None = None
    razorpay_monthly_plan_id: str | None = None
    razorpay_yearly_plan_id: str | None = None
    trial_days: int = 7
    trial_amount_paise: int = 100  # Rs 1
    past_due_grace_days: int = 3
    # Secret, at least 32 characters, never changed. Needed to offer the trial. See app/trials.py.
    trial_hash_key: str | None = None

    # Ingestion
    dedup_window_minutes: int = 15

    @field_validator("trial_hash_key")
    @classmethod
    def _long_enough(cls, key: str | None) -> str | None:
        if key and len(key) < 32:
            raise ValueError("TRIAL_HASH_KEY needs at least 32 characters")
        return key


@lru_cache
def get_settings() -> Settings:
    return Settings()

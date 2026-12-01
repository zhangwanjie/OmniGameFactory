from pathlib import Path
from types import MappingProxyType
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]

# User-selected project profile. Explicit on every request; legacy temperature
# environment entries must not silently override the same profile for one role.
QWEN_SAMPLING = MappingProxyType({
    'temperature': 0.7,
    'top_p': 0.8,
    'top_k': 20,
    'repetition_penalty': 1.05,
})


class Settings(BaseSettings):
    app_name: str = "OmniGame Factory"
    environment: str = "development"
    database_url: str = f"sqlite+aiosqlite:///{PROJECT_ROOT / 'data' / 'omnigame.db'}"

    # OpenAI-compatible local inference endpoint (vLLM on DGX Spark).
    llm_base_url: str = "http://127.0.0.1:8001/v1"
    llm_model: str = "Qwen3-Coder-30B-A3B-Instruct-FP8"
    llm_api_key: str = ""
    llm_timeout_seconds: float = 300.0
    llm_max_tokens: int = 2048

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


settings = Settings()

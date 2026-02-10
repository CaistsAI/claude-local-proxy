"""Configuration management for Claude Proxy."""
import logging
from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # Server settings
    host: str = "0.0.0.0"
    port: int = 8082

    # vLLM backend settings
    openai_base_url: str = "http://localhost:8000/v1"
    default_vllm_model: str = "meta-llama/Meta-Llama-3.1-70B-Instruct"

    # Timeouts (seconds)
    request_timeout: float = 300.0
    connect_timeout: float = 10.0

    # Logging
    log_level: str = "debug"

    # Thinking threshold: system prompt shorter than this disables thinking
    # Lightweight tasks (topic classification etc.) have short prompts (~1.6K chars)
    thinking_threshold_chars: int = 5000

    # Model mapping: Claude model name -> Backend model name
    # Default uses environment variable DEFAULT_VLLM_MODEL
    # This mapping is checked first, then falls back to default_vllm_model
    model_mapping: dict[str, str] = {}

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()


def setup_logging(level: str = "info") -> None:
    """Configure logging for the application."""
    log_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

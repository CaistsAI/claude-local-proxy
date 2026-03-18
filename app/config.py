"""Configuration management for Claude Proxy."""
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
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
    log_level: str = "info"

    # thinking_threshold_chars: removed - thinking is now always enabled except for haiku requests

    # System prompt mode
    # true: pass through Claude Code's system prompt as-is (no phase prompts)
    # false: replace with phase-specific prompts (legacy behavior)
    passthrough_system_prompt: bool = False

    # Enable thinking mode for the backend model
    # Qwen3-Coder-Next does NOT support thinking — set to false
    # Models that support thinking (e.g. Qwen3-Coder) can set to true
    enable_thinking: bool = False

    # Token count inflation multiplier reported to Claude Code.
    # Higher values trigger compaction sooner, preventing long-context degradation.
    # Example: 4 means 25K actual tokens are reported as 100K.
    token_inflation: int = 4

    # Model mapping: Claude model name -> Backend model name
    # Default uses environment variable DEFAULT_VLLM_MODEL
    # This mapping is checked first, then falls back to default_vllm_model
    model_mapping: dict[str, str] = {}

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()


def setup_logging(level: str = "info") -> None:
    """Configure logging for the application."""
    log_level = getattr(logging, level.upper(), logging.INFO)
    fmt = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"
    formatter = logging.Formatter(fmt, datefmt=datefmt)

    # stdout handler
    logging.basicConfig(
        level=log_level,
        format=fmt,
        datefmt=datefmt,
    )

    # File handler (logs/proxy.log, 10MB x 5 generations)
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)
    file_handler = RotatingFileHandler(
        log_dir / "proxy.log",
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(log_level)
    file_handler.setFormatter(formatter)
    logging.getLogger().addHandler(file_handler)

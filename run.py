#!/usr/bin/env python3
"""Startup script for Claude Proxy."""
import uvicorn

from app.config import get_settings

if __name__ == "__main__":
    settings = get_settings()
    print(f"Starting Claude Proxy on {settings.host}:{settings.port}")
    print(f"vLLM backend: {settings.openai_base_url}")

    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
        log_level=settings.log_level,
    )

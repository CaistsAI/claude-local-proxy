"""vLLM OpenAI-compatible API client."""
import json
import logging
from typing import AsyncGenerator

import httpx

from app.config import get_settings
from app.models.openai import OpenAIChatRequest, OpenAIChatResponse

logger = logging.getLogger(__name__)


class VLLMClient:
    """Async client for vLLM OpenAI-compatible API."""

    def __init__(self):
        settings = get_settings()
        self.base_url = settings.openai_base_url.rstrip("/")
        self.timeout = httpx.Timeout(
            connect=settings.connect_timeout,
            read=settings.request_timeout,
            write=settings.request_timeout,
            pool=settings.request_timeout,
        )

    async def chat_completion(
        self,
        request: OpenAIChatRequest,
    ) -> OpenAIChatResponse:
        """Send non-streaming chat completion request."""
        url = f"{self.base_url}/chat/completions"
        payload = request.model_dump(exclude_none=True)

        logger.debug(f"Sending request to vLLM: {url}")
        logger.debug(f"Payload: {json.dumps(payload, indent=2)}")

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            data = response.json()
            logger.debug(f"vLLM response: {json.dumps(data, indent=2)}")
            return OpenAIChatResponse(**data)

    async def chat_completion_stream(
        self,
        request: OpenAIChatRequest,
    ) -> AsyncGenerator[dict, None]:
        """Send streaming chat completion request and yield chunks."""
        url = f"{self.base_url}/chat/completions"
        payload = request.model_dump(exclude_none=True)
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}

        logger.debug(f"Sending streaming request to vLLM: {url}")

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            async with client.stream("POST", url, json=payload) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    if line.startswith("data: "):
                        data_str = line[6:]  # Remove "data: " prefix
                        if data_str.strip() == "[DONE]":
                            logger.debug("Received [DONE] from vLLM")
                            break
                        try:
                            chunk = json.loads(data_str)
                            yield chunk
                        except json.JSONDecodeError as e:
                            logger.warning(f"Failed to parse chunk: {e}")
                            continue

    async def tokenize(self, text: str) -> int:
        """Count tokens using vLLM's tokenize endpoint."""
        # /tokenize is outside /v1, so strip /v1 suffix from base_url
        base = self.base_url.removesuffix("/v1").removesuffix("/v1/")
        url = f"{base}/tokenize"
        settings = get_settings()
        payload = {"model": settings.default_vllm_model, "prompt": text}

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            data = response.json()
            return data.get("count", 0)

    async def check_health(self) -> bool:
        """Check if vLLM backend is healthy."""
        try:
            url = f"{self.base_url}/models"
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(url)
                return response.status_code == 200
        except Exception as e:
            logger.error(f"vLLM health check failed: {e}")
            return False

    async def list_models(self) -> list[str]:
        """List available models from vLLM."""
        try:
            url = f"{self.base_url}/models"
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.get(url)
                response.raise_for_status()
                data = response.json()
                return [model["id"] for model in data.get("data", [])]
        except Exception as e:
            logger.error(f"Failed to list models: {e}")
            return []


# Singleton instance
_client: VLLMClient | None = None


def get_vllm_client() -> VLLMClient:
    """Get the vLLM client singleton."""
    global _client
    if _client is None:
        _client = VLLMClient()
    return _client

"""Shared asynchronous Chat Completions client for diagnosis and improvements."""

from contextlib import asynccontextmanager
from functools import partial
import os

from openai import AsyncOpenAI

from .concurrency import ModelSlots
from .headers import merge_headers
from .http import async_model_http_client
from .request_log import complete_chat
from .streaming import attach_async_streaming


@asynccontextmanager
async def chat_completions(settings, operation, count_request):
    base = settings.base_url.strip().rstrip("/").removesuffix("/chat/completions").rstrip("/")
    headers = merge_headers({"Authorization": f"Bearer {settings.api_key or 'EMPTY'}"}, settings.headers,
                            stream=settings.stream)
    trust_env = os.getenv("DETECTOR_HTTP_TRUST_ENV", "").strip().lower() in {"1", "true", "yes", "on"}
    transport = async_model_http_client(trust_env=trust_env, timeout=settings.timeout, follow_redirects=True,
                                        event_hooks={"request": [count_request]})
    if settings.stream:
        attach_async_streaming(transport)
    ModelSlots.for_settings(settings).attach_async(transport, operation=operation, model=settings.model,
                                                      max_retries=settings.max_retries)
    async with AsyncOpenAI(base_url=base, api_key=settings.api_key or "EMPTY", default_headers=headers,
                           timeout=settings.timeout, max_retries=0, http_client=transport) as client:
        yield partial(complete_chat, client, model=settings.model, stream=settings.stream,
                      extra_body=settings.request_parameters)

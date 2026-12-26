"""TLS policy for outbound model traffic only, including isolated workers."""

import os

import httpx


def verify_model_ssl() -> bool:
    value = os.getenv("TRACELENS_MODEL_VERIFY_SSL", "false").strip().lower()
    return value not in {"false", "0", "off", "no"}


def model_http_client(**options) -> httpx.Client:
    return httpx.Client(verify=verify_model_ssl(), **options)


def async_model_http_client(**options) -> httpx.AsyncClient:
    return httpx.AsyncClient(verify=verify_model_ssl(), **options)

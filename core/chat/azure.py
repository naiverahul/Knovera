"""Azure OpenAI client. Credentials only from settings/env."""

from __future__ import annotations

from urllib.parse import urlparse, urlunparse

from django.conf import settings


class AzureNotConfigured(Exception):
    pass


class AzureError(Exception):
    pass


def normalize_endpoint(raw: str) -> str:
    """AzureOpenAI wants the resource root, not a Foundry /openai/v1 copy-paste."""
    url = (raw or "").strip()
    if not url:
        return ""
    parsed = urlparse(url)
    path = (parsed.path or "").rstrip("/")
    if path in {"/openai/v1", "/openai"}:
        path = ""
    return urlunparse((parsed.scheme, parsed.netloc, path, "", "", "")).rstrip("/")


def configured() -> bool:
    return bool(
        normalize_endpoint(getattr(settings, "AZURE_OPENAI_ENDPOINT", ""))
        and getattr(settings, "AZURE_OPENAI_API_KEY", "")
        and getattr(settings, "AZURE_OPENAI_DEPLOYMENT", "")
    )


def usage_of(resp) -> tuple[int, int]:
    u = getattr(resp, "usage", None)
    if u is None:
        return 0, 0
    return int(getattr(u, "prompt_tokens", 0) or 0), int(getattr(u, "completion_tokens", 0) or 0)


def complete(messages, tools):
    if not configured():
        raise AzureNotConfigured("AI is not configured.")
    try:
        from openai import AzureOpenAI
    except ImportError as exc:
        raise AzureError("AI client is missing.") from exc
    client = AzureOpenAI(
        api_key=settings.AZURE_OPENAI_API_KEY,
        api_version=getattr(settings, "AZURE_OPENAI_API_VERSION", "2024-12-01-preview"),
        azure_endpoint=normalize_endpoint(settings.AZURE_OPENAI_ENDPOINT),
    )
    kwargs = {
        "model": settings.AZURE_OPENAI_DEPLOYMENT,
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
        "max_completion_tokens": int(getattr(settings, "CHAT_OUTPUT_MAX_TOKENS", 800)),
    }
    try:
        return client.chat.completions.create(**kwargs)
    except TypeError:
        kwargs.pop("max_completion_tokens", None)
        kwargs["max_tokens"] = int(getattr(settings, "CHAT_OUTPUT_MAX_TOKENS", 800))
        try:
            return client.chat.completions.create(**kwargs)
        except Exception as exc:
            raise AzureError("AI request failed.") from exc
    except Exception as exc:
        raise AzureError("AI request failed.") from exc

import logging
import os
import re
import threading
import time
from email.utils import parsedate_to_datetime
from datetime import timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

logger = logging.getLogger(__name__)

GROQ_MODEL_DEFAULTS = {
    "fast": "openai/gpt-oss-20b",
    "smart": "openai/gpt-oss-120b",
}


def _configured_groq_models() -> dict[str, str]:
    return {
        "fast": os.getenv("GROQ_FAST_MODEL") or GROQ_MODEL_DEFAULTS["fast"],
        "smart": os.getenv("GROQ_SMART_MODEL") or GROQ_MODEL_DEFAULTS["smart"],
    }


GROQ_MODELS = _configured_groq_models()
GEMINI_MODEL = "gemini-3.5-flash"
OPENROUTER_MODEL = "openrouter/free"
REQUEST_TIMEOUT_SECONDS = 30
GROQ_MAX_COMPLETION_TOKENS = 4096
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 0.5
_provider_lock = threading.Lock()
_provider_next_call: dict[str, float] = {}
_provider_cooldown_until: dict[str, float] = {}


class ProviderRateLimited(RuntimeError):
    def __init__(self, provider: str, retry_after: float):
        super().__init__(f"{provider} rate limited")
        self.provider = provider
        self.retry_after = max(0.0, retry_after)


def _groq_min_interval() -> float:
    try:
        return max(0.0, float(os.getenv("LLM_MIN_INTERVAL_SECONDS_GROQ", "7")))
    except ValueError:
        logger.warning("Invalid LLM_MIN_INTERVAL_SECONDS_GROQ; using default")
        return 7.0


def _provider_interval(provider: str) -> float:
    return _groq_min_interval() if provider.casefold() == "groq" else 0.0


def _rate_limit_delay(response: requests.Response) -> float:
    headers = response.headers or {}
    value = headers.get("Retry-After") or headers.get("retry-after")
    if isinstance(value, str) and value.strip():
        try:
            return max(0.0, float(value))
        except (ValueError, TypeError):
            try:
                reset_at = parsedate_to_datetime(value)
                if reset_at.tzinfo is None:
                    reset_at = reset_at.replace(tzinfo=timezone.utc)
                return max(0.0, reset_at.timestamp() - time.time())
            except (TypeError, ValueError, OverflowError):
                pass
    reset = headers.get("x-ratelimit-reset-requests") or headers.get("x-ratelimit-reset-tokens")
    if reset:
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(ms|s|m)?\s*", reset, re.I)
        if match:
            amount = float(match.group(1))
            return amount / 1000 if match.group(2) and match.group(2).casefold() == "ms" else amount * 60 if match.group(2) and match.group(2).casefold() == "m" else amount
    return _groq_min_interval()


def _reserve_provider_slot(provider: str, deadline: Optional[float]) -> None:
    now = time.monotonic()
    with _provider_lock:
        allowed_at = max(_provider_next_call.get(provider, now), _provider_cooldown_until.get(provider, now))
        wait = max(0.0, allowed_at - now)
        if deadline is not None and wait >= deadline - now:
            raise TimeoutError("LLM request time budget exhausted")
        _provider_next_call[provider] = max(now, allowed_at) + _provider_interval(provider)
    if wait:
        time.sleep(wait)
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError("LLM request time budget exhausted")


def _defer_provider(provider: str, seconds: float) -> None:
    with _provider_lock:
        _provider_cooldown_until[provider] = max(
            _provider_cooldown_until.get(provider, 0.0),
            time.monotonic() + max(0.0, seconds),
        )

Message = Mapping[str, Any]
API_KEY_ENV_VARS = ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY")


def _request_timeout(
    deadline: Optional[float],
    minimum_timeout: float = 0,
) -> float:
    if deadline is None:
        return max(REQUEST_TIMEOUT_SECONDS, minimum_timeout)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("LLM request time budget exhausted")
    return max(minimum_timeout, min(REQUEST_TIMEOUT_SECONDS, remaining))


def _safe_error_body(response: Optional[requests.Response]) -> str:
    if response is None:
        return ""
    body = response.text
    for env_var in API_KEY_ENV_VARS:
        api_key = os.getenv(env_var)
        if api_key:
            body = body.replace(api_key, "[REDACTED]")
    return body[:200]


def _post_json(
    provider: str,
    url: str,
    headers: Mapping[str, str],
    payload: Mapping[str, Any],
    deadline: Optional[float] = None,
    minimum_timeout: float = 0,
) -> Mapping[str, Any]:
    for attempt in range(MAX_ATTEMPTS):
        try:
            _reserve_provider_slot(provider, deadline)
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=_request_timeout(deadline, minimum_timeout),
            )
            if response.status_code == 429:
                delay = _rate_limit_delay(response)
                _defer_provider(provider, delay)
                raise ProviderRateLimited(provider, delay)
            if response.status_code >= 500:
                if attempt < MAX_ATTEMPTS - 1:
                    delay = BACKOFF_SECONDS * (2 ** attempt)
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("LLM request time budget exhausted")
                        delay = min(delay, remaining)
                    time.sleep(delay)
                    continue
            response.raise_for_status()
            return response.json()
        except (requests.Timeout, requests.ConnectionError):
            if attempt == MAX_ATTEMPTS - 1:
                raise
            delay = BACKOFF_SECONDS * (2 ** attempt)
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("LLM request time budget exhausted")
                delay = min(delay, remaining)
            time.sleep(delay)
        except ProviderRateLimited:
            raise
        except requests.HTTPError as error:
            response = error.response
            status_code = response.status_code if response is not None else None
            logger.warning(
                "%s provider HTTP error status=%s response_body=%r",
                provider,
                status_code,
                _safe_error_body(response),
            )
            if (status_code == 429 or (status_code is not None and status_code >= 500)) and attempt < MAX_ATTEMPTS - 1:
                delay = BACKOFF_SECONDS * (2 ** attempt)
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("LLM request time budget exhausted")
                    delay = min(delay, remaining)
                time.sleep(delay)
                continue
            raise
    raise RuntimeError(f"{provider} request failed after retries")


def _openai_messages_payload(
    model: str,
    messages: Sequence[Message],
    json_mode: bool,
    max_completion_tokens: Optional[int] = None,
    reasoning_effort: Optional[str] = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"model": model, "messages": list(messages)}
    if max_completion_tokens is not None:
        payload["max_completion_tokens"] = max_completion_tokens
    if reasoning_effort is not None:
        payload["reasoning_effort"] = reasoning_effort
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    return payload


def _response_text(data: Mapping[str, Any]) -> str:
    text = data["choices"][0]["message"]["content"]
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Provider returned no text")
    return text


def _call_groq(
    messages: Sequence[Message],
    model_tier: str,
    json_mode: bool = False,
    deadline: Optional[float] = None,
) -> str:
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not set")
    model = GROQ_MODELS[model_tier]
    data = _post_json(
        "Groq",
        "https://api.groq.com/openai/v1/chat/completions",
        {"Authorization": f"Bearer {api_key}"},
        _openai_messages_payload(
            model,
            messages,
            json_mode,
            max_completion_tokens=GROQ_MAX_COMPLETION_TOKENS,
            reasoning_effort="low" if model_tier == "fast" else None,
        ),
        deadline,
    )
    return _response_text(data)


def _gemini_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part["text"]
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    raise ValueError("Gemini message content must be text")


def _call_gemini(
    messages: Sequence[Message],
    json_mode: bool = False,
    deadline: Optional[float] = None,
) -> str:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set")

    contents = []
    system_text = []
    for message in messages:
        role = message.get("role", "user")
        text = _gemini_text(message.get("content", ""))
        if role in ("system", "developer"):
            system_text.append(text)
        else:
            contents.append({
                "role": "model" if role == "assistant" else "user",
                "parts": [{"text": text}],
            })

    payload: dict[str, Any] = {"contents": contents}
    if system_text:
        payload["systemInstruction"] = {"parts": [{"text": "\n".join(system_text)}]}
    if json_mode:
        payload["generationConfig"] = {"responseMimeType": "application/json"}

    data = _post_json(
        "Gemini",
        f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent",
        {"Content-Type": "application/json", "x-goog-api-key": api_key},
        payload,
        deadline,
        minimum_timeout=30,
    )
    text = "".join(
        part["text"]
        for part in data["candidates"][0]["content"]["parts"]
        if "text" in part
    )
    if not text.strip():
        raise ValueError("Gemini returned no text")
    return text


def _call_openrouter(
    messages: Sequence[Message],
    json_mode: bool = False,
    deadline: Optional[float] = None,
) -> str:
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY is not set")
    data = _post_json(
        "OpenRouter",
        "https://openrouter.ai/api/v1/chat/completions",
        {"Authorization": f"Bearer {api_key}"},
        _openai_messages_payload(OPENROUTER_MODEL, messages, json_mode),
        deadline,
    )
    return _response_text(data)


def llm_call(
    messages: Sequence[Message],
    model_tier: str,
    json_mode: bool = False,
    deadline: Optional[float] = None,
) -> Optional[str]:
    """Return generated text, or None after logging when all providers fail."""
    if not isinstance(model_tier, str) or model_tier not in GROQ_MODELS:
        logger.error("LLM call rejected: unknown model tier %r", model_tier)
        return None

    providers = (
        (
            "Groq",
            lambda: _call_groq(messages, model_tier, json_mode, deadline),
        ),
        (
            "Gemini",
            lambda: _call_gemini(messages, json_mode)
            if deadline is None
            else _call_gemini(messages, json_mode, deadline),
        ),
        (
            "OpenRouter",
            lambda: _call_openrouter(messages, json_mode)
            if deadline is None
            else _call_openrouter(messages, json_mode, deadline),
        ),
    )
    rate_limited: list[ProviderRateLimited] = []
    for provider, call in providers:
        if deadline is not None and time.monotonic() >= deadline:
            logger.error("LLM request time budget exhausted before %s", provider)
            break
        try:
            result = call()
            logger.info("LLM response served by %s", provider)
            return result
        except Exception as error:
            if isinstance(error, ProviderRateLimited):
                rate_limited.append(error)
            logger.warning(
                "%s LLM provider failed (%s); trying the next provider",
                provider,
                type(error).__name__,
            )

    if rate_limited:
        raise max(rate_limited, key=lambda error: error.retry_after)
    logger.error("LLM request failed: all configured providers were unavailable")
    return None

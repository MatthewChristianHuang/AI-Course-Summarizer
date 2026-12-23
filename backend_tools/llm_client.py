"""Shared client for configured OpenAI-compatible chat-completions APIs."""

from __future__ import annotations

import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from backend_tools.llm_config import chat_completions_url, reasoning_options


def chat_completion_content(
    messages: list[dict[str, str]],
    model: str,
    api_key: str,
    timeout: float = 120,
    max_tokens: int | None = None,
    include_reasoning_options: bool = False,
) -> str:
    """Request a chat completion and return its text content."""
    payload: dict[str, Any] = {
        "model": model,
        "stream": False,
        "response_format": {"type": "json_object"},
        "messages": messages,
    }
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    if include_reasoning_options:
        payload["reasoning"] = reasoning_options()

    request = Request(
        chat_completions_url(),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise RuntimeError(
            f"The LLM provider returned HTTP {exc.code}. Check the API key, model "
            "availability, account limits, and provider response."
        ) from exc
    except URLError as exc:
        raise RuntimeError(
            f"Could not reach the configured LLM endpoint: {exc.reason}. "
            "Check the network connection and endpoint URL."
        ) from exc
    except TimeoutError as exc:
        raise RuntimeError(
            f"The configured LLM endpoint did not respond within {timeout} seconds."
        ) from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError("The LLM provider returned an invalid response object.") from exc

    if not isinstance(result, dict):
        raise RuntimeError("The LLM provider returned an invalid response object.")
    choices = result.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        error = result.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        detail = message if isinstance(message, str) else "unexpected response format"
        raise RuntimeError(f"The LLM provider did not return a completion: {detail}.")
    completion = choices[0].get("message")
    if not isinstance(completion, dict):
        raise RuntimeError("The LLM provider returned an empty or unexpected completion.")
    content = completion.get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "".join(
            part["text"]
            for part in content
            if isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
        )
    else:
        raise RuntimeError("The LLM provider returned an empty or unexpected completion.")
    if not text.strip():
        raise RuntimeError("The LLM provider returned an empty or unexpected completion.")
    return text

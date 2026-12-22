"""Generate consolidated course- and school-level learning outcomes."""

from __future__ import annotations

import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


LLM_URL = os.environ.get(
    "LLM_URL", "https://openrouter.ai/api/v1/chat/completions"
)
_MIN_OUTCOMES = 10
_MAX_OUTCOMES = 15
_MAX_INPUT_CHARACTERS = 100_000
_PROMPT = """You are an expert curriculum designer.
Consolidate the supplied {source_level} learning outcomes into 10 to 15 distinct,
measurable {target_level} learning outcomes. Merge overlapping outcomes while
preserving meaningful skills and concepts. Keep every outcome grounded in the
supplied outcomes; do not introduce new topics or unsupported capabilities.
Each outcome should describe one assessable learner behavior and start with a
clear action verb. Return only a JSON object with this shape:
{{"learning_outcomes":["..."]}}"""


def _validated_outcomes(content: str) -> list[str]:
    try:
        result = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ValueError("The response was not valid JSON.") from exc
    if not isinstance(result, dict):
        raise ValueError("The response must be a JSON object.")
    outcomes = result.get("learning_outcomes")
    if not isinstance(outcomes, list) or not all(
        isinstance(outcome, str) and outcome.strip() for outcome in outcomes
    ):
        raise ValueError("'learning_outcomes' must be an array of non-empty strings.")
    if not _MIN_OUTCOMES <= len(outcomes) <= _MAX_OUTCOMES:
        raise ValueError(
            f"The response must contain {_MIN_OUTCOMES} to {_MAX_OUTCOMES} "
            f"learning outcomes; received {len(outcomes)}."
        )
    normalized = [" ".join(outcome.split()) for outcome in outcomes]
    if len({outcome.casefold() for outcome in normalized}) != len(normalized):
        raise ValueError("Learning outcomes must be distinct.")
    return normalized


def _completion(
    messages: list[dict[str, str]],
    model: str,
    api_key: str,
    timeout: float,
) -> str:
    payload = {
        "model": model,
        "stream": False,
        "response_format": {"type": "json_object"},
        "messages": messages,
    }
    request = Request(
        LLM_URL,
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
            f"OpenRouter returned HTTP {exc.code}. Check the API key, model "
            "availability, account limits, and provider response."
        ) from exc
    except URLError as exc:
        raise RuntimeError(
            f"Could not reach OpenRouter: {exc.reason}. Check the network connection."
        ) from exc
    except TimeoutError as exc:
        raise RuntimeError(
            f"OpenRouter did not respond within {timeout} seconds."
        ) from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError("OpenRouter returned an invalid response object.") from exc

    if not isinstance(result, dict):
        raise RuntimeError("OpenRouter returned an invalid response object.")
    choices = result.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        error = result.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        detail = message if isinstance(message, str) else "unexpected response format"
        raise RuntimeError(f"OpenRouter did not return a completion: {detail}.")
    message = choices[0].get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise RuntimeError("OpenRouter returned an empty or unexpected completion.")
    return message["content"]


def _generate_learning_outcomes(
    source_outcomes: list[str],
    source_level: str,
    target_level: str,
    model: str | None = None,
    timeout: float = 120,
    openrouter_api_key: str | None = None,
) -> list[str]:
    """Consolidate source outcomes into 10-15 distinct outcomes at a target level.

    Only the supplied learning outcomes are sent to OpenRouter. Invalid model
    output receives one correction attempt, then raises an actionable error.
    """
    if not source_outcomes or any(
        not isinstance(outcome, str) or not outcome.strip()
        for outcome in source_outcomes
    ):
        raise ValueError(
            f"At least one non-empty {source_level} learning outcome is required for "
            "LLM consolidation."
        )
    encoded_outcomes = json.dumps(source_outcomes, ensure_ascii=False)
    if len(encoded_outcomes) > _MAX_INPUT_CHARACTERS:
        raise ValueError(
            f"{source_level.capitalize()} learning outcomes exceed the "
            f"{_MAX_INPUT_CHARACTERS}-character limit for LLM consolidation."
        )

    api_key = openrouter_api_key or os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        raise ValueError(
            "Set the OPENROUTER_API_KEY environment variable before using "
            "LLM learning outcome consolidation."
        )
    selected_model = model or os.environ.get("OPENROUTER_MODEL") or "openrouter/free"
    messages = [
        {
            "role": "system",
            "content": _PROMPT.format(
                source_level=source_level,
                target_level=target_level,
            ),
        },
        {
            "role": "user",
            "content": f"{source_level.upper()} LEARNING OUTCOMES:\n"
            + encoded_outcomes,
        },
    ]

    for attempt in range(2):
        content = _completion(messages, selected_model, api_key, timeout)
        try:
            return _validated_outcomes(content)
        except ValueError as exc:
            if attempt == 1:
                raise ValueError(
                    "OpenRouter could not produce 10-15 valid, distinct "
                    f"{target_level} learning outcomes after one correction "
                    f"attempt: {exc}"
                ) from exc
            messages.append({"role": "assistant", "content": content})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Correct the previous response. {exc} Return a JSON object "
                        "with exactly 10 to 15 distinct, non-empty strings in "
                        f"'learning_outcomes' as {target_level} learning outcomes."
                    ),
                }
            )
    raise RuntimeError("Learning outcome generation ended unexpectedly.")


def generate_course_learning_outcomes(
    lecture_outcomes: list[str],
    model: str | None = None,
    timeout: float = 120,
    openrouter_api_key: str | None = None,
) -> list[str]:
    """Consolidate lecture outcomes into 10-15 distinct course outcomes."""
    return _generate_learning_outcomes(
        lecture_outcomes,
        "lecture",
        "course-level",
        model=model,
        timeout=timeout,
        openrouter_api_key=openrouter_api_key,
    )


def generate_school_learning_outcomes(
    course_outcomes: list[str],
    model: str | None = None,
    timeout: float = 120,
    openrouter_api_key: str | None = None,
) -> list[str]:
    """Consolidate course outcomes into 10-15 distinct school outcomes."""
    return _generate_learning_outcomes(
        course_outcomes,
        "course",
        "school-level",
        model=model,
        timeout=timeout,
        openrouter_api_key=openrouter_api_key,
    )


def generate_programme_learning_outcomes(
    course_outcomes: list[str],
    model: str | None = None,
    timeout: float = 120,
    openrouter_api_key: str | None = None,
) -> list[str]:
    """Consolidate course outcomes into 10-15 distinct programme outcomes."""
    return _generate_learning_outcomes(
        course_outcomes,
        "course",
        "programme-level",
        model=model,
        timeout=timeout,
        openrouter_api_key=openrouter_api_key,
    )

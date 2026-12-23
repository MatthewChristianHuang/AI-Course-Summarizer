"""Generate consolidated course- and school-level learning outcomes."""

from __future__ import annotations

import json

from backend_tools.llm_config import (
    OUTCOME_CONSOLIDATION_PROMPT,
    OUTCOME_CORRECTION_PROMPT,
    api_key as configured_api_key,
    model_name,
)
from backend_tools.llm_client import chat_completion_content

_MIN_OUTCOMES = 10
_MAX_OUTCOMES = 15
_MAX_INPUT_CHARACTERS = 100_000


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
    return chat_completion_content(messages, model, api_key, timeout)


def _generate_learning_outcomes(
    source_outcomes: list[str],
    source_level: str,
    target_level: str,
    model: str | None = None,
    timeout: float = 120,
    openrouter_api_key: str | None = None,
) -> list[str]:
    """Consolidate source outcomes into 10-15 distinct target-level outcomes.

    Only the supplied learning outcomes are sent to the configured provider.
    Invalid model output receives one correction attempt.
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

    selected_api_key = configured_api_key(openrouter_api_key)
    if not selected_api_key:
        raise ValueError(
            "Set LLM_API_KEY or OPENROUTER_API_KEY before using LLM learning "
            "outcome consolidation."
        )
    selected_model = model_name(model)
    messages = [
        {
            "role": "system",
            "content": OUTCOME_CONSOLIDATION_PROMPT.format(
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
        content = _completion(messages, selected_model, selected_api_key, timeout)
        try:
            return _validated_outcomes(content)
        except ValueError as exc:
            if attempt == 1:
                raise ValueError(
                    "The LLM provider could not produce 10-15 valid, distinct "
                    f"{target_level} learning outcomes after one correction "
                    f"attempt: {exc}"
                ) from exc
            messages.append({"role": "assistant", "content": content})
            messages.append(
                {
                    "role": "user",
                    "content": OUTCOME_CORRECTION_PROMPT.format(
                        error=exc,
                        target_level=target_level,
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

"""Generate a source-grounded course outline using a configured LLM provider."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from backend_tools.DocumentParser import extract_document
from backend_tools.llm_config import (
    LECTURE_SYSTEM_PROMPT,
    api_key as configured_api_key,
    chat_completions_url,
    model_name,
    reasoning_options,
)
from backend_tools.normalizer import (
    bloom_level_description,
    bloom_level_distribution,
    evidence_quote_matches,
    expected_provenance_values,
    normalize_raw_ai_response,
)
from backend_tools.schema_validation import (
    load_json_schema,
    validate_json_schema,
)
from backend_tools.web_reports import render_pdf


def _append_source(
    source_text: dict[str, str],
    source_id: str,
    text: str,
) -> None:
    """Utility: Add non-empty text to a source-ID bucket."""
    normalized = text.strip()
    if not normalized:
        return
    previous = source_text.get(source_id)
    source_text[source_id] = (
        f"{previous}\n{normalized}" if previous else normalized
    )


def _image_ocr_text(image: dict[str, Any]) -> str:
    """Utility: Collect recognized text from an extracted image node."""
    children = image.get("children", [])
    if not isinstance(children, list):
        return ""
    return "\n".join(
        child["text"]
        for child in children
        if isinstance(child, dict)
        and child.get("type") == "text"
        and isinstance(child.get("text"), str)
    )


def build_source_material(document: dict[str, Any]) -> dict[str, str]:
    """Utility: Flatten extracted content while preserving source IDs."""
    content = document.get("content")
    if not isinstance(content, list):
        raise ValueError("Input JSON must contain an extracted-document 'content' list.")

    source_text: dict[str, str] = {}
    metadata = document.get("metadata", {})
    if isinstance(metadata, dict):
        metadata_text = "\n".join(
            f"{key}: {value}"
            for key, value in metadata.items()
            if isinstance(value, str) and value.strip()
        )
    else:
        metadata_text = ""
    source_name = document.get("source")
    if isinstance(source_name, str) and source_name.strip():
        metadata_text = f"source: {source_name}\n{metadata_text}".strip()
    if metadata_text:
        _append_source(source_text, "document:metadata", metadata_text)

    for index, item in enumerate(content, start=1):
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == "page":
            source_id = f"page:{item.get('number', index)}"
            parts = [item.get("text", "")]
            blocks = item.get("blocks", [])
            if isinstance(blocks, list):
                for block in blocks:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "image":
                        parts.append(_image_ocr_text(block))
                    elif isinstance(block.get("text"), str):
                        parts.append(block["text"])
                    elif block.get("type") == "table":
                        parts.append(json.dumps(block.get("rows", []), ensure_ascii=False))
            _append_source(source_text, source_id, "\n".join(
                part for part in parts if isinstance(part, str)
            ))
        elif item_type == "slide":
            source_id = f"slide:{item.get('number', index)}"
            parts: list[str] = []
            blocks = item.get("blocks", [])
            if isinstance(blocks, list):
                for block in blocks:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "image":
                        parts.append(_image_ocr_text(block))
                    elif isinstance(block.get("text"), str):
                        parts.append(block["text"])
                    elif block.get("type") == "table":
                        parts.append(json.dumps(block.get("rows", []), ensure_ascii=False))
            _append_source(source_text, source_id, "\n".join(parts))
        elif item_type == "paragraph" and isinstance(item.get("text"), str):
            _append_source(source_text, f"paragraph:{index}", item["text"])
        elif item_type == "table":
            _append_source(
                source_text,
                f"table:{index}",
                json.dumps(item.get("rows", []), ensure_ascii=False),
            )
        elif item_type == "image":
            image_text = _image_ocr_text(item)
            if image_text:
                _append_source(
                    source_text,
                    f"image:{item.get('name', index)}",
                    image_text,
                )

    if not any(source_id != "document:metadata" for source_id in source_text):
        raise ValueError("No extractable text was found in the input document.")
    return source_text


def validate_course_document(document: dict[str, Any]) -> None:
    """Utility: Check the outline fields and optional provenance structure."""
    required = {
        "lecture_title",
        "lecture_no",
        "learning_outcomes",
        "learning_outcome_assessments",
        "topics",
        "bloom_level",
    }
    missing = sorted(required.difference(document))
    if missing:
        raise ValueError(
            "Course JSON is missing required field(s): " + ", ".join(missing)
        )

    # FIXED: Added trailing comma to make it a tuple
    for field in ("lecture_title",):
        value = document[field]
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"'{field}' must be a non-empty string or null.")

    lecture_no = document["lecture_no"]
    if lecture_no is not None and (
        isinstance(lecture_no, bool) or not isinstance(lecture_no, (int, str))
    ):
        raise ValueError("'lecture_no' must be a string, integer, or null.")
    if isinstance(lecture_no, str) and not lecture_no.strip():
        raise ValueError("'lecture_no' must be a non-empty string or null.")

    outcomes = document["learning_outcomes"]
    if not isinstance(outcomes, list):
        raise ValueError("'learning_outcomes' must be a list of strings.")
    if any(not isinstance(outcome, str) or not outcome.strip() for outcome in outcomes):
        raise ValueError("Each learning outcome must be a non-empty string.")

    assessments = document["learning_outcome_assessments"]
    if not isinstance(assessments, list) or len(assessments) != len(outcomes):
        raise ValueError(
            "'learning_outcome_assessments' must contain one entry per learning outcome."
        )
    bloom_levels = {"Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create"}
    for index, (assessment, outcome) in enumerate(zip(assessments, outcomes), start=1):
        if not isinstance(assessment, dict):
            raise ValueError(f"Learning outcome assessment {index} must be an object.")
        if "learning_outcome" not in assessment or "bloom_level" not in assessment:
            raise ValueError(
                f"Learning outcome assessment {index} is missing required fields."
            )
        if assessment.get("learning_outcome") != outcome:
            raise ValueError(
                f"Learning outcome assessment {index} must match learning_outcomes[{index - 1}]."
            )
        level = assessment.get("bloom_level")
        if level is not None and (
            not isinstance(level, str) or level not in bloom_levels
        ):
            raise ValueError(
                f"Learning outcome assessment {index} has an invalid Bloom level."
            )

    topics = document["topics"]
    if not isinstance(topics, list):
        raise ValueError("'topics' must be a list of topic objects.")
    for index, topic in enumerate(topics, start=1):
        if not isinstance(topic, dict):
            raise ValueError(f"Topic {index} must be an object.")
        if not isinstance(topic.get("topic"), str) or not topic["topic"].strip():
            raise ValueError(f"Topic {index} must have a non-empty 'topic' string.")
        subtopics = topic.get("subtopics")
        if not isinstance(subtopics, list):
            raise ValueError(f"Topic {index} 'subtopics' must be a list.")
        if any(not isinstance(item, str) or not item.strip() for item in subtopics):
            raise ValueError(f"Topic {index} subtopics must be non-empty strings.")

    bloom_level = document["bloom_level"]
    if not isinstance(bloom_level, dict):
        raise ValueError("'bloom_level' must be an object.")
    for field in ("level", "bloom_description"):
        value = bloom_level.get(field)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"'bloom_level.{field}' must be a non-empty string or null.")

    provenance = document.get("provenance")
    if provenance is not None:
        if not isinstance(provenance, list):
            raise ValueError("'provenance' must be a list.")
        for index, item in enumerate(provenance, start=1):
            if not isinstance(item, dict):
                raise ValueError(f"Provenance item {index} must be an object.")
            field = item.get("field")
            if field is not None and not isinstance(field, str):
                raise ValueError(
                    f"Provenance item {index} 'field' must be a string or null."
                )
            status = item.get("status")
            if status is not None and (
                not isinstance(status, str)
                or status not in {"explicit", "inferred", "unknown"}
            ):
                raise ValueError(
                    f"Provenance item {index} status must be explicit, inferred, unknown, or null."
                )
            evidence = item.get("evidence")
            if evidence is not None and not isinstance(evidence, list):
                raise ValueError(
                    f"Provenance item {index} 'evidence' must be a list or null."
                )
            for evidence_index, reference in enumerate(evidence or [], start=1):
                if not isinstance(reference, dict):
                    raise ValueError(
                        f"Provenance item {index} evidence {evidence_index} must be an object."
                    )
                if any(
                    not isinstance(reference.get(key), str)
                    or not reference[key].strip()
                    for key in ("source", "quote")
                ):
                    raise ValueError(
                        f"Provenance item {index} evidence {evidence_index} "
                        "needs non-empty 'source' and 'quote' strings."
                    )
    validate_json_schema(document, "lecture_summary.schema.json", "Lecture outline")


def _get_source_content(source_id: str, source_text: dict[str, str]) -> str | None:
    """Helper: Retrieve source text supporting flexible slide/page prefix formatting."""
    if source_id in source_text:
        return source_text[source_id]
    
    clean_id = re.sub(r"^(slide|page|paragraph|table|image|p|s)[:_\s]*", "", source_id, flags=re.IGNORECASE)
    
    for candidate_key in source_text:
        if candidate_key == clean_id or candidate_key.endswith(f":{clean_id}") or candidate_key.endswith(f"_{clean_id}"):
            return source_text[candidate_key]
            
    return None


def validate_generated_course(
    document: dict[str, Any],
    source_text: dict[str, str],
) -> None:
    """Utility: Validate supplied provenance paths and evidence quotes."""
    validate_course_document(document)
    provenance = document.get("provenance")
    if provenance is None:
        return

    expected = expected_provenance_values(document)
    actual: dict[str, dict[str, Any]] = {}
    for item in provenance:
        field = item.get("field")
        if not isinstance(field, str) or not field.strip():
            continue
        if field in actual:
            raise ValueError(f"Duplicate provenance entry for '{field}'.")
        actual[field] = item

    extra = sorted(set(actual).difference(expected))
    if extra:
        unexpected = [field for field in extra if field not in {"course_code", "course_title"}]
        if unexpected:
            raise ValueError("Invalid provenance field paths (unexpected: " + ", ".join(unexpected) + ").")
    actual = {field: item for field, item in actual.items() if field in expected}

    for field, item in actual.items():
        value = expected[field]
        status = item.get("status")
        evidence = item.get("evidence") or []
        if status is None and not evidence:
            continue
        if value is None:
            if status != "unknown" or evidence:
                raise ValueError(
                    f"Unknown field '{field}' must use status 'unknown' and no evidence."
                )
            continue
        if status == "unknown":
            raise ValueError(f"Known field '{field}' cannot have status 'unknown'.")
        if status == "explicit" and not evidence:
            raise ValueError(f"Field '{field}' needs source evidence.")
        for reference in evidence:
            source_id = reference["source"]
            source = _get_source_content(source_id, source_text)
            if source is None:
                raise ValueError(
                    f"Field '{field}' references unknown source '{source_id}'."
                )
            if not evidence_quote_matches(reference["quote"], source):
                raise ValueError(
                    f"Evidence quote for '{field}' was not found in source '{source_id}'."
                )


def _provenance_constrained_schema(
    schema: dict[str, Any],
    required_paths: list[str],
) -> dict[str, Any]:
    """Utility: Restrict retry provenance paths to paths derived from the outline."""
    constrained_schema = copy.deepcopy(schema)
    field_schema = (
        constrained_schema["properties"]["provenance"]["items"]["properties"]["field"]
    )
    field_schema["enum"] = [*required_paths, "", None]
    return constrained_schema


def _write_generation_debug(
    path: Path,
    provider: str,
    model: str,
    attempts: list[dict[str, Any]],
) -> Path:
    """Utility: Persist failed model responses and validation errors locally."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "provider": provider,
                "model": model,
                "attempts": attempts,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _completion_diagnostic(
    api_result: dict[str, Any],
    choice: dict[str, Any],
    message: dict[str, Any] | None,
) -> dict[str, Any]:
    usage = api_result.get("usage")
    completion_tokens = (
        usage.get("completion_tokens") if isinstance(usage, dict) else None
    )
    completion_details = (
        usage.get("completion_tokens_details") if isinstance(usage, dict) else None
    )
    return {
        "response_id": api_result.get("id"),
        "response_model": api_result.get("model"),
        "finish_reason": choice.get("finish_reason"),
        "message_role": message.get("role") if message else None,
        "content_type": (
            type(message.get("content")).__name__ if message else "missing message"
        ),
        "has_reasoning": bool(
            message and (message.get("reasoning") or message.get("reasoning_content"))
        ),
        "completion_tokens": completion_tokens,
        "reasoning_tokens": (
            completion_details.get("reasoning_tokens")
            if isinstance(completion_details, dict)
            else None
        ),
        "has_refusal": bool(message and message.get("refusal")),
    }


def _completion_text(content: Any) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        text_parts = [
            item["text"]
            for item in content
            if isinstance(item, dict)
            and item.get("type") == "text"
            and isinstance(item.get("text"), str)
        ]
        if text_parts:
            return "".join(text_parts)
    return None


def _generate_with_provider(
    source_material: dict[str, str],
    model: str,
    api_key: str,
    timeout: float,
    max_input_characters: int,
    schema: dict[str, Any],
    correction_prompt: str = "",
    raw_responses: list[str] | None = None,
    response_diagnostics: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Utility: Request and normalize a structured completion from the provider."""
    material = "\n\n".join(
        f"[{source_id}]\n{text}" for source_id, text in source_material.items()
    )
    if len(material) > max_input_characters:
        raise ValueError(
            f"Extracted source material is {len(material)} characters, above the "
            f"limit of {max_input_characters}. Increase --max-input-characters "
            "or process a smaller lecture file."
        )

    system_prompt = (
        LECTURE_SYSTEM_PROMPT
        + correction_prompt
        + "\nJSON schema:\n"
        + json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    )
    payload = {
        "model": model,
        "stream": False,
        "response_format": {"type": "json_object"},
        "reasoning": reasoning_options(),
        "messages": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": "SOURCE MATERIAL BEGINS\n"
                + material
                + "\nSOURCE MATERIAL ENDS",
            },
        ],
    }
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
            api_result = json.loads(response.read().decode("utf-8"))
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

    if not isinstance(api_result, dict):
        raise RuntimeError("The LLM provider returned an invalid response object.")
    choices = api_result.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        error = api_result.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            detail = message if isinstance(message, str) else "unspecified API error"
        else:
            detail = "unexpected response format"
        raise RuntimeError(f"The LLM provider did not return a completion: {detail}.")

    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, dict):
        message = None
    diagnostic = _completion_diagnostic(api_result, choice, message)
    if response_diagnostics is not None:
        response_diagnostics.append(diagnostic)
    content = _completion_text(message.get("content")) if message else None
    if content is None or not content.strip():
        finish_reason = diagnostic["finish_reason"] or "not provided"
        response_id = diagnostic["response_id"] or "not provided"
        details = (
            f"finish_reason={finish_reason}, response_id={response_id}, "
            f"content_type={diagnostic['content_type']}, "
            f"has_reasoning={diagnostic['has_reasoning']}, "
            f"completion_tokens={diagnostic['completion_tokens']}, "
            f"reasoning_tokens={diagnostic['reasoning_tokens']}"
        )
        if diagnostic["has_refusal"]:
            details += ", provider marked the response as a refusal"
        raise RuntimeError(
            "The LLM provider returned no text completion "
            f"({details}). If finish_reason is 'length', lower "
            "LLM_REASONING_MAX_TOKENS or select a model with a larger output budget."
        )
    if raw_responses is not None:
        raw_responses.append(content)
    try:
        result = json.loads(content)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"The LLM provider did not return valid JSON "
            f"(line {exc.lineno}, column {exc.colno})."
        ) from exc
    if not isinstance(result, dict):
        raise RuntimeError("The LLM provider's JSON response root must be an object.")
    return normalize_raw_ai_response(content, source_material)


def generate_lecture_json(
    input_path: Path,
    model: str | None = None,
    timeout: float = 600,
    max_input_characters: int = 100_000,
    allow_remote: bool = False,
    openrouter_api_key: str | None = None,
    debug_output_path: Path | None = None,
) -> dict[str, Any]:
    """Utility: Extract a lecture and generate a validated outline with optional provenance."""
    if not input_path.is_file():
        raise FileNotFoundError(f"Input file does not exist: {input_path}")

    if input_path.suffix.lower() == ".json":
        try:
            parsed_document = json.loads(input_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Invalid input JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
            ) from exc
        if not isinstance(parsed_document, dict):
            raise ValueError("Input JSON root must be an object.")
    else:
        parsed_document = extract_document(input_path)

    source_material = build_source_material(parsed_document)
    schema = load_json_schema("lecture_summary.schema.json")
    raw_responses: list[str] = []
    if not allow_remote:
        raise ValueError(
            "The configured LLM sends extracted lecture content to a hosted service. "
            "Review your institution's data rules, then pass --allow-remote "
            "or check the upload consent box to confirm this document may be sent."
        )
    selected_api_key = configured_api_key(openrouter_api_key)
    if not selected_api_key:
        raise ValueError(
            "Set LLM_API_KEY or OPENROUTER_API_KEY before using the configured "
            "LLM provider."
        )
    selected_model = model_name(model)

    def generate(
        correction_prompt: str = "",
        response_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Utility: Call the configured LLM provider with the current prompt/schema."""
        return _generate_with_provider(
            source_material,
            model=selected_model,
            api_key=selected_api_key,
            timeout=timeout,
            max_input_characters=max_input_characters,
            schema=response_schema or schema,
            correction_prompt=correction_prompt,
            raw_responses=raw_responses,
            response_diagnostics=response_diagnostics,
        )

    attempts: list[dict[str, Any]] = []
    response_diagnostics: list[dict[str, Any]] = []

    def generate_and_record(
        correction_prompt: str = "",
        response_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Utility: Run generation and retain its raw response for diagnostics."""
        response_count = len(raw_responses)
        diagnostic_count = len(response_diagnostics)
        try:
            response = generate(correction_prompt, response_schema)
        except RuntimeError as exc:
            diagnostic = (
                response_diagnostics[-1]
                if len(response_diagnostics) > diagnostic_count
                else {}
            )
            attempts.append(
                {
                    "error": str(exc),
                    "response_metadata": diagnostic,
                }
            )
            output_path = debug_output_path or input_path.with_name(
                f"{input_path.stem}_generation_debug.json"
            )
            try:
                _write_generation_debug(
                    output_path,
                    "configured-llm-provider",
                    selected_model,
                    attempts,
                )
            except OSError as debug_exc:
                raise RuntimeError(
                    f"{exc} Additionally, provider diagnostics could not be saved: "
                    f"{debug_exc}"
                ) from exc
            raise RuntimeError(
                f"{exc} Provider diagnostics saved to {output_path}."
            ) from exc
        raw_response = (
            raw_responses[response_count]
            if len(raw_responses) > response_count
            else json.dumps(response, ensure_ascii=False, indent=2)
        )
        attempts.append(
            {
                "raw_response": raw_response
            }
        )
        return normalize_raw_ai_response(
            json.dumps(response, ensure_ascii=False),
            source_material,
        )

    result = generate_and_record()
    try:
        validate_generated_course(result, source_material)
    except ValueError as exc:
        attempts[-1]["validation_error"] = str(exc)
        if not str(exc).startswith("Invalid provenance field paths ("):
            output_path = debug_output_path or input_path.with_name(
                f"{input_path.stem}_generation_debug.json"
            )
            _write_generation_debug(
                output_path,
                "openrouter",
                selected_model,
                attempts,
            )
            raise ValueError(
                f"{exc} Model response saved to {output_path}."
            ) from exc
        required_paths = sorted(expected_provenance_values(result))
        correction_prompt = (
            "\nYour previous response had invalid provenance paths. Generate a "
            "new complete JSON object from the source material. The provenance "
            "field value must be selected from the schema's allowed paths, with "
            "each required path represented once. A field is a JSON path, never "
            "a value such as a course title like Computer Science. Evidence "
            "sources must be actual source IDs from the supplied source material, "
            "never JSON field paths such as learning_outcomes[2]. For "
            "bloom_level.level, cite source evidence supporting a learning outcome. "
            + json.dumps(required_paths, ensure_ascii=False)
            + "."
        )
        constrained_schema = _provenance_constrained_schema(schema, required_paths)
        result = generate_and_record(correction_prompt, constrained_schema)
        try:
            validate_generated_course(result, source_material)
        except ValueError as retry_exc:
            attempts[-1]["validation_error"] = str(retry_exc)
            output_path = debug_output_path or input_path.with_name(
                f"{input_path.stem}_generation_debug.json"
            )
            _write_generation_debug(
                output_path,
                "openrouter",
                selected_model,
                attempts,
            )
            raise ValueError(
                "Generated outline still failed validation after one "
                f"schema-constrained retry: {retry_exc} Model responses saved to "
                f"{output_path}."
            ) from retry_exc
    if not result["learning_outcomes"]:
        provenance = result.get("provenance")
        if not isinstance(provenance, list):
            provenance = []
            result["provenance"] = provenance
        topic_evidence = next(
            (
                item["evidence"][0]
                for item in provenance
                if isinstance(item, dict)
                and item.get("field") == "topics[0].topic"
                and item.get("evidence")
            ),
            None,
        )
        if result["topics"] and topic_evidence:
            outcome = f"Describe the key ideas of {result['topics'][0]['topic']}."
            evidence = topic_evidence
        else:
            source_id, source = next(
                (
                    (source_id, text)
                    for source_id, text in source_material.items()
                    if source_id != "document:metadata" and text.strip()
                ),
                (None, None),
            )
            quote = (
                next((line.strip() for line in source.splitlines() if line.strip()), "")
                if source
                else ""
            )[:180]
            if not source_id or not quote:
                raise ValueError(
                    "No learning outcome could be grounded in the extracted lecture content."
                )
            outcome = "Describe the main ideas presented in this lecture."
            evidence = {"source": source_id, "quote": quote}

        result["learning_outcomes"] = [outcome]
        result["learning_outcome_assessments"] = [
            {"learning_outcome": outcome, "bloom_level": "Understand"}
        ]
        result["bloom_level"]["level"] = "Understand"
        result["bloom_level"]["bloom_description"] = bloom_level_description(
            "Understand"
        )
        result["provenance"] = [
            item
            for item in provenance
            if not isinstance(item, dict)
            or item.get("field") != "learning_outcomes"
        ]
        result["provenance"].append(
            {
                "field": "learning_outcomes[0]",
                "status": "inferred",
                "evidence": [evidence],
            }
        )
        bloom_provenance = next(
            (
                item
                for item in result["provenance"]
                if isinstance(item, dict)
                and item.get("field") == "bloom_level.level"
            ),
            None,
        )
        if bloom_provenance is None:
            result["provenance"].append(
                {
                    "field": "bloom_level.level",
                    "status": "inferred",
                    "evidence": [evidence],
                }
            )
        else:
            bloom_provenance["status"] = "inferred"
            bloom_provenance["evidence"] = [evidence]
    result["source_document"] = parsed_document.get("source", input_path.name)
    return result


def _render_course_outline_pdf(
    document: dict[str, Any],
    output_path: Path,
) -> None:
    """Utility: Render an outline and any available evidence as a PDF."""
    lecture_title = document.get("lecture_title") or "Lecture title not stated"
    lecture_no = (
        document["lecture_no"]
        if document.get("lecture_no") is not None
        else "not stated"
    )
    topics = [
        f"{topic['topic']}: "
        + (
            "; ".join(topic["subtopics"])
            if topic["subtopics"]
            else "No subtopics recorded"
        )
        for topic in document["topics"]
    ]
    bloom = document["bloom_level"]
    assessments = document["learning_outcome_assessments"]
    outcome_lines = [
        f"{item['learning_outcome']} — Bloom level: "
        f"{item['bloom_level'] or 'Not determined'}"
        for item in assessments
    ]
    distribution = bloom_level_distribution(assessments)
    evidence = [
        f"{item['field']} ({item.get('status') or 'not provided'}): "
        + "; ".join(
            f"{reference['source']}: {reference['quote']}"
            for reference in (item.get("evidence") or [])
            if isinstance(reference, dict)
            and isinstance(reference.get("source"), str)
            and isinstance(reference.get("quote"), str)
        )
        for item in (document.get("provenance") or [])
        if isinstance(item, dict)
        and isinstance(item.get("field"), str)
        and item["field"].strip()
    ]
    render_pdf(
        output_path,
        lecture_title,
        f"Lecture {lecture_no}",
        [
            ("Learning Outcomes and Bloom Levels", outcome_lines),
            (
                "Bloom Level Distribution by Learning Outcome",
                [
                    f"{item['level']}: {item['count']} "
                    f"({item['percentage']}%)"
                    for item in distribution["items"]
                ],
            ),
            ("Topics and Subtopics", topics),
            (
                "Bloom's Taxonomy",
                [
                    f"{bloom['level'] or 'Not determined'} — "
                    f"{bloom['bloom_description'] or 'The source does not provide enough evidence.'}"
                ],
            ),
            ("Source Evidence", evidence),
        ],
    )


def main() -> int:
    """Utility: Run the lecture outline generation command-line interface."""
    parser = argparse.ArgumentParser(
        description=(
            "Extract lecture content and create a source-grounded course JSON "
            "with the configured LLM provider."
        )
    )
    parser.add_argument(
        "input",
        type=Path,
        help="PDF, DOCX, PPTX, image, or extracted-document JSON",
    )
    parser.add_argument(
        "--model",
        help=(
            "LLM model override; defaults to LLM_MODEL / OPENROUTER_MODEL or "
            "'openrouter/free'"
        ),
    )
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Confirm extracted lecture text may be sent to the hosted LLM provider",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Output course JSON (defaults to <input>_course.json)",
    )
    parser.add_argument(
        "--pdf-output",
        type=Path,
        help="Output course PDF (defaults to the JSON output path with .pdf)",
    )
    parser.add_argument(
        "--debug-output",
        type=Path,
        help=(
            "Where to save raw model responses if generated output fails "
            "validation (defaults beside the input)"
        ),
    )
    parser.add_argument(
        "--no-pdf",
        action="store_true",
        help="Write only the course JSON, without rendering a PDF",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=600,
        help="LLM request timeout in seconds (default: 600)",
    )
    parser.add_argument(
        "--max-input-characters",
        type=int,
        default=100_000,
        help="Maximum extracted text characters sent to the model (default: 100000)",
    )
    args = parser.parse_args()

    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero.")
    if args.max_input_characters <= 0:
        parser.error("--max-input-characters must be greater than zero.")

    default_output = args.input.with_name(f"{args.input.stem}_course.json")
    output_path = args.output or default_output
    pdf_output_path = args.pdf_output or output_path.with_suffix(".pdf")
    if output_path.resolve() == args.input.resolve():
        parser.error("The output JSON path must not overwrite the input.")
    if not args.no_pdf and pdf_output_path.resolve() == args.input.resolve():
        parser.error("The output PDF path must not overwrite the input.")
    if not args.no_pdf and pdf_output_path.resolve() == output_path.resolve():
        parser.error("The JSON and PDF output paths must be different.")
    try:
        result = generate_lecture_json(
            args.input,
            model=args.model,
            timeout=args.timeout,
            max_input_characters=args.max_input_characters,
            allow_remote=args.allow_remote,
            debug_output_path=args.debug_output,
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        if not args.no_pdf:
            _render_course_outline_pdf(result, pdf_output_path)
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"Error: {exc}\n")

    print(f"Wrote course JSON to {output_path}")
    if not args.no_pdf:
        print(f"Wrote course PDF to {pdf_output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
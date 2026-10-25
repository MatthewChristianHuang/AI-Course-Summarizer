"""Normalize raw AI completions into the course-outline data contract."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any


def normalized_quote(text: str) -> str:
    """Utility: Normalize whitespace and case for evidence comparisons.

    Input: Any string.
    Output: The case-folded string with repeated whitespace collapsed."""
    return " ".join(text.casefold().split())


def expected_provenance_values(document: dict[str, Any]) -> dict[str, Any]:
    """Utility: Derive provenance paths represented by an outline.

    Input: An outline with outcomes, topics, and Bloom fields.
    Output: A mapping from provenance path to field value."""
    values: dict[str, Any] = {
        "lecture_title": document["lecture_title"],
        "course_title": document["course_title"],
        "course_code": document["course_code"],
        "lecture_no": document["lecture_no"],
        "bloom_level.level": document["bloom_level"]["level"],
    }
    outcomes = document["learning_outcomes"]
    if outcomes:
        values.update(
            {f"learning_outcomes[{index}]": value for index, value in enumerate(outcomes)}
        )
    else:
        values["learning_outcomes"] = None

    topics = document["topics"]
    if topics:
        for topic_index, topic in enumerate(topics):
            topic_path = f"topics[{topic_index}]"
            values[f"{topic_path}.topic"] = topic["topic"]
            if topic["subtopics"]:
                values.update(
                    {
                        f"{topic_path}.subtopics[{subtopic_index}]": subtopic
                        for subtopic_index, subtopic in enumerate(topic["subtopics"])
                    }
                )
            else:
                values[f"{topic_path}.subtopics"] = None
    else:
        values["topics"] = None
    return values


def bloom_level_description(level: Any) -> str | None:
    """Utility: Return the standard plain-language meaning of a Bloom level.

    Input: A Bloom taxonomy level name.
    Output: Its concise definition, or None for an unknown level.
    """
    descriptions = {
        "remember": "Recall relevant facts, terms, and basic concepts.",
        "understand": "Explain ideas or concepts in one's own words.",
        "apply": "Use knowledge or procedures to complete a task or solve a problem.",
        "analyze": "Break information into parts and examine relationships or evidence.",
        "evaluate": "Make and justify judgments using criteria or evidence.",
        "create": "Combine ideas or elements to produce an original, coherent result.",
    }
    if not isinstance(level, str):
        return None
    return descriptions.get(level.casefold())


def _normalize_source_reference(
    source_reference: str,
    source_material: dict[str, str],
) -> str:
    """Utility: Map model source labels to parser-generated source IDs.

    Input: A source label and extracted source mapping.
    Output: A matching source ID, or the unchanged label."""
    if source_reference in source_material:
        return source_reference

    normalized = source_reference.strip()
    if not normalized:
        return normalized

    page_reference = re.fullmatch(
        r"(page|slide|paragraph|table|image)[\s:_-]+(\d+)",
        normalized,
        flags=re.IGNORECASE,
    )
    if page_reference:
        canonical_reference = (
            f"{page_reference.group(1).casefold()}:{page_reference.group(2)}"
        )
        if canonical_reference in source_material:
            return canonical_reference

    candidate_name = Path(normalized).name.casefold()
    for source_id, content in source_material.items():
        if source_id == "document:metadata" and "source:" in content.casefold():
            metadata_source = content.splitlines()[0]
            if metadata_source.casefold().startswith("source:"):
                metadata_name = metadata_source.split(":", 1)[1].strip().casefold()
                if metadata_name == candidate_name or metadata_name in normalized.casefold():
                    return source_id
        if Path(source_id).name.casefold() == candidate_name:
            return source_id

    return source_reference


def _merge_duplicate_provenance_entries(document: dict[str, Any]) -> None:
    """Utility: Combine duplicate path/status entries without losing evidence.

    Input: A parsed outline that may contain repeated provenance entries.
    Output: None; mutates the outline so each path/status pair occurs once."""
    provenance = document.get("provenance")
    if not isinstance(provenance, list):
        return

    merged: list[Any] = []
    positions: dict[tuple[str, str | None], int] = {}
    for item in provenance:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("field"), str)
            or not item["field"].strip()
            or item.get("status") is not None
            and not isinstance(item.get("status"), str)
            or item.get("evidence") is not None
            and not isinstance(item.get("evidence"), list)
        ):
            merged.append(item)
            continue

        key = (item["field"], item.get("status"))
        existing_index = positions.get(key)
        if existing_index is None:
            positions[key] = len(merged)
            merged.append(item)
            continue

        existing = merged[existing_index]
        existing_evidence = existing.get("evidence")
        if not isinstance(existing_evidence, list):
            existing_evidence = []
            existing["evidence"] = existing_evidence
        for reference in item.get("evidence") or []:
            if reference not in existing_evidence:
                existing_evidence.append(reference)

    document["provenance"] = merged


def _complete_source_verifiable_provenance(
    document: dict[str, Any],
    source_material: dict[str, str],
) -> None:
    """Utility: Add missing provenance only when the field value occurs verbatim in source text.

    Input: An outline and extracted source mapping.
    Output: None; appends only source-grounded or unknown entries."""
    provenance = document.get("provenance")
    if not isinstance(provenance, list):
        return

    try:
        expected = expected_provenance_values(document)
    except (KeyError, TypeError):
        return

    existing_fields = {
        item["field"]
        for item in provenance
        if isinstance(item, dict) and isinstance(item.get("field"), str)
    }
    for field, value in expected.items():
        if field in existing_fields:
            continue
        if value is None:
            provenance.append(
                {"field": field, "status": "unknown", "evidence": []}
            )
            continue

        quote = str(value)
        normalized_value = normalized_quote(quote)
        evidence = None
        for source_id, source in source_material.items():
            normalized_source = normalized_quote(source)
            if isinstance(value, int) and not isinstance(value, bool):
                match = re.search(
                    rf"(?<!\w){re.escape(normalized_value)}(?!\w)",
                    normalized_source,
                )
                if match:
                    evidence = {"source": source_id, "quote": quote}
                    break
            elif normalized_value and normalized_value in normalized_source:
                evidence = {"source": source_id, "quote": quote}
                break

        if evidence is not None:
            provenance.append(
                {
                    "field": field,
                    "status": "explicit",
                    "evidence": [evidence],
                }
            )


def normalize_raw_ai_response(
    raw_response: str,
    source_material: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Utility: Parse and normalize a raw AI completion for app/report use.

    Input: Raw JSON or fenced model text and optional source mapping.
    Output: The normalized outline mapping; malformed JSON raises RuntimeError."""
    cleaned = raw_response.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = cleaned.removesuffix("```").strip()

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Model response was not valid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno})."
        ) from exc

    if not isinstance(parsed, dict):
        raise RuntimeError("Model response root must be an object.")

    title = parsed.get("lecture_title")
    if not isinstance(title, str) or not title.strip():
        topics = parsed.get("topics")
        parsed["lecture_title"] = (
            topics[0].get("topic")
            if isinstance(topics, list)
            and topics
            and isinstance(topics[0], dict)
            and isinstance(topics[0].get("topic"), str)
            else None
        )

    provenance = parsed.get("provenance")
    if isinstance(provenance, list):
        parsed["provenance"] = [
            item
            for item in provenance
            if not (
                isinstance(item, dict)
                and item.get("field") == "bloom_level.bloom_description"
            )
        ]

    bloom_level = parsed.get("bloom_level")
    if isinstance(bloom_level, dict):
        bloom_level["bloom_description"] = bloom_level_description(
            bloom_level.get("level")
        )

    if source_material is not None:
        provenance = parsed.get("provenance")
        if isinstance(provenance, list):
            for item in provenance:
                if not isinstance(item, dict):
                    continue
                evidence = item.get("evidence")
                if not isinstance(evidence, list):
                    continue
                for reference in evidence:
                    if not isinstance(reference, dict):
                        continue
                    source_id = reference.get("source")
                    if isinstance(source_id, str):
                        reference["source"] = _normalize_source_reference(
                            source_id,
                            source_material,
                        )
        _merge_duplicate_provenance_entries(parsed)
        _complete_source_verifiable_provenance(parsed, source_material)

    return parsed

"""Normalize raw AI completions into the course-outline data contract."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any


def normalized_quote(text: str) -> str:
    """Utility: Normalize punctuation, whitespace, and case for evidence comparisons."""
    # Strip all non-alphanumeric characters (bullets, brackets, punctuation) to compare word tokens
    cleaned = re.sub(r"[^\w\s]", " ", text)
    return " ".join(cleaned.casefold().split())


def canonical_bloom_level(level: Any) -> str | None:
    """Utility: Normalize common Bloom taxonomy labels to canonical names."""
    if not isinstance(level, str):
        return None
    normalized = re.sub(r"[\s_-]+", " ", level.strip().casefold())
    aliases = {
        "remember": "Remember",
        "remembering": "Remember",
        "knowledge": "Remember",
        "understand": "Understand",
        "understanding": "Understand",
        "comprehension": "Understand",
        "apply": "Apply",
        "applying": "Apply",
        "application": "Apply",
        "analyze": "Analyze",
        "analyzing": "Analyze",
        "analysis": "Analyze",
        "analyse": "Analyze",
        "analysing": "Analyze",
        "evaluate": "Evaluate",
        "evaluating": "Evaluate",
        "evaluation": "Evaluate",
        "create": "Create",
        "creating": "Create",
        "creation": "Create",
        "synthesis": "Create",
        "synthesizing": "Create",
    }
    return aliases.get(normalized)


def expected_provenance_values(document: dict[str, Any]) -> dict[str, Any]:
    """Utility: Derive provenance paths represented by an outline."""
    values: dict[str, Any] = {
        "lecture_title": document.get("lecture_title"),
        "lecture_no": document.get("lecture_no"),
        "bloom_level.level": document.get("bloom_level", {}).get("level"),
    }
    if "course_title" in document:
        values["course_title"] = document["course_title"]
    if "course_code" in document:
        values["course_code"] = document["course_code"]
    outcomes = document.get("learning_outcomes", [])
    if outcomes:
        values.update(
            {f"learning_outcomes[{index}]": value for index, value in enumerate(outcomes)}
        )
    else:
        values["learning_outcomes"] = None

    topics = document.get("topics", [])
    if topics:
        for topic_index, topic in enumerate(topics):
            if not isinstance(topic, dict):
                continue
            topic_path = f"topics[{topic_index}]"
            if isinstance(topic.get("topic"), str):
                values[f"{topic_path}.topic"] = topic["topic"]
            subtopics = topic.get("subtopics", [])
            if isinstance(subtopics, list) and subtopics:
                values.update(
                    {
                        f"{topic_path}.subtopics[{subtopic_index}]": subtopic
                        for subtopic_index, subtopic in enumerate(subtopics)
                    }
                )
            else:
                values[f"{topic_path}.subtopics"] = None
    else:
        values["topics"] = None
    return values


def bloom_level_description(level: Any) -> str | None:
    """Utility: Return the standard plain-language meaning of a Bloom level."""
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
    quote: str,
    source_material: dict[str, str],
) -> str:
    """Utility: Map model source labels or quotes to correct source IDs."""
    if source_reference in source_material:
        source_text = source_material[source_reference]
        if normalized_quote(quote) in normalized_quote(source_text):
            return source_reference

    normalized = source_reference.strip()
    
    # 1. Fuzzy key resolution for prefixes like "slide:3", "slide_3", "page 3"
    clean_num = re.sub(r"^(slide|page|paragraph|table|image|p|s)[:_\s]*", "", normalized, flags=re.IGNORECASE)
    for key in source_material:
        if key == clean_num or key.endswith(f":{clean_num}") or key.endswith(f"_{clean_num}"):
            return key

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

    norm_q = normalized_quote(quote)
    if norm_q:
        for source_id, text in source_material.items():
            if norm_q in normalized_quote(text):
                return source_id

    source_hint = normalized_quote(source_reference)
    if source_hint:
        for source_id, text in source_material.items():
            if source_hint in normalized_quote(text):
                return source_id

    return source_reference


def _clean_provenance_field_paths(
    document: dict[str, Any],
) -> None:
    """Utility: Remap unindexed array paths while preserving invalid paths for validation retries."""
    provenance = document.get("provenance")
    if not isinstance(provenance, list):
        return

    try:
        expected = expected_provenance_values(document)
    except Exception:
        expected = {}

    cleaned: list[dict[str, Any]] = []
    for item in provenance:
        if not isinstance(item, dict):
            continue
        field = item.get("field")
        if not isinstance(field, str) or not field.strip():
            continue

        if field in ("bloom_level.bloom_description", "source_document"):
            continue

        if field == "learning_outcomes" and "learning_outcomes[0]" in expected:
            field = "learning_outcomes[0]"
            item["field"] = field
        elif field.endswith(".subtopics") and field not in expected:
            mapped_field = f"{field}[0]"
            if mapped_field in expected:
                field = mapped_field
                item["field"] = field

        cleaned.append(item)

    document["provenance"] = cleaned


def _merge_duplicate_provenance_entries(document: dict[str, Any]) -> None:
    """Utility: Combine duplicate path/status entries without losing evidence."""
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
    """Utility: Add missing provenance paths when field values occur verbatim."""
    provenance = document.get("provenance")
    if not isinstance(provenance, list):
        return

    try:
        expected = expected_provenance_values(document)
    except (KeyError, TypeError):
        return

    for field, value in list(expected.items()):
        matches = [
            item
            for item in provenance
            if isinstance(item, dict)
            and item.get("field") == field
        ]
        if value is None:
            for item in matches:
                item["status"] = "unknown"
                item["evidence"] = []
            if not matches:
                provenance.append(
                    {"field": field, "status": "unknown", "evidence": []}
                )
            continue

        if matches:
            continue

        if field == "course_title":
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
    """Utility: Parse and normalize a raw AI completion for app/report use."""
    cleaned = raw_response.strip()

    # 1. Strip Markdown code fences (```json ... ```)
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = cleaned.removesuffix("```").strip()

    # 2. Extract JSON object substring if conversational preamble is present
    json_match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if json_match:
        cleaned = json_match.group(0)

    # 3. Parse JSON
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Model response was not valid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno}). "
            f"Raw content snippet: {raw_response[:200]!r}"
        ) from exc

    if not isinstance(parsed, dict):
        raise RuntimeError("Model response root must be an object.")

    # 4. Remap common model alias keys to expected schema contract
    key_aliases = {
        "l": "lecture_title",
        "title": "lecture_title",
        "lecture": "lecture_title",
        "lecture_name": "lecture_title",
        "no": "lecture_no",
        "num": "lecture_no",
        "lecture_num": "lecture_no",
        "outcomes": "learning_outcomes",
        "learning_outcome": "learning_outcomes",
        "bloom": "bloom_level",
    }
    for alias, canonical in key_aliases.items():
        if alias in parsed and canonical not in parsed:
            parsed[canonical] = parsed.pop(alias)

    # 5. Guarantee required schema fields exist with default fallbacks
    if "lecture_title" not in parsed:
        parsed["lecture_title"] = None
    if "lecture_no" not in parsed:
        parsed["lecture_no"] = None
    if "learning_outcomes" not in parsed or not isinstance(parsed["learning_outcomes"], list):
        parsed["learning_outcomes"] = []
    if "topics" not in parsed or not isinstance(parsed["topics"], list):
        parsed["topics"] = []
    
    # Sanitize bloom_level structure
    bloom_level = parsed.get("bloom_level")
    if isinstance(bloom_level, str):
        parsed["bloom_level"] = {"level": bloom_level, "bloom_description": None}
    elif not isinstance(bloom_level, dict):
        parsed["bloom_level"] = {"level": None, "bloom_description": None}

    # 6. Fallback title deduction if missing or blank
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

    # 7. Normalize Bloom taxonomy level
    bloom_level = parsed.get("bloom_level")
    if isinstance(bloom_level, dict):
        raw_level = bloom_level.get("level")
        bloom_level["level"] = canonical_bloom_level(raw_level)
        bloom_level["bloom_description"] = bloom_level_description(
            bloom_level.get("level")
        )
        if bloom_level["level"] is None:
            for item in parsed.get("provenance", []) or []:
                if isinstance(item, dict) and item.get("field") == "bloom_level.level":
                    item["status"] = "unknown"
                    item["evidence"] = []

    _clean_provenance_field_paths(parsed)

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
                    quote = reference.get("quote", "")
                    if isinstance(source_id, str) and isinstance(quote, str):
                        reference["source"] = _normalize_source_reference(
                            source_id,
                            quote,
                            source_material,
                        )
        if isinstance(parsed.get("provenance"), list):
            _merge_duplicate_provenance_entries(parsed)
            _complete_source_verifiable_provenance(parsed, source_material)

    return parsed
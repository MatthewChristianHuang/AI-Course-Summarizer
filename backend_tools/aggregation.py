"""Standalone deterministic course and school aggregation."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from backend_tools.normalizer import canonical_bloom_level


_SCHEMA_VERSION = 1
_BLOOM_ORDER = ("Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create")
_BLOOM_RANK = {level.casefold(): index for index, level in enumerate(_BLOOM_ORDER)}


def _require_mapping(value: Any, label: str) -> dict[str, Any]:
    """Utility: Require an object value.

    Input: Arbitrary value and its field label.
    Output: The value as a mapping, or ValueError for invalid input.
    """
    if not isinstance(value, dict):
        raise ValueError(f"'{label}' must be an object.")
    return value


def _require_text(value: Any, label: str, allow_empty: bool = False) -> str:
    """Utility: Validate a text field.

    Input: Arbitrary value, field label, and whether empty text is allowed.
    Output: The text value, or ValueError for invalid input.
    """
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        expectation = "a string" if allow_empty else "a non-empty string"
        raise ValueError(f"'{label}' must be {expectation}.")
    return value


def _string_list(value: Any, label: str) -> list[str]:
    """Utility: Validate a list of non-empty strings.

    Input: Arbitrary value and field label.
    Output: The string list, or ValueError for invalid input.
    """
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(f"'{label}' must be an array of non-empty strings.")
    return value


def _deduplicate(values: list[str]) -> list[str]:
    """Utility: Deduplicate strings ignoring case and repeated whitespace.

    Input: Strings to merge.
    Output: First-seen, whitespace-normalized unique strings.
    """
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        cleaned = " ".join(value.split())
        key = cleaned.casefold()
        if key and key not in seen:
            result.append(cleaned)
            seen.add(key)
    return result


def _schema_version(data: dict[str, Any]) -> None:
    """Utility: Reject unsupported aggregation input versions.

    Input: Versioned aggregation payload.
    Output: None; raises ValueError when the version is unsupported.
    """
    version = data.get("schema_version")
    if isinstance(version, bool) or version != _SCHEMA_VERSION:
        raise ValueError(
            f"'schema_version' must be {_SCHEMA_VERSION}; "
            "convert the input to the documented aggregation input format."
        )


def _validate_lecture(lecture: Any, index: int) -> dict[str, Any]:
    """Utility: Validate and normalize one lecture record.

    Input: Lecture mapping and its zero-based position in the input list.
    Output: A validated lecture mapping, or ValueError for invalid fields.
    """
    item = _require_mapping(lecture, f"lectures[{index}]")
    for field in ("lecture_no", "lecture_title", "learning_outcomes", "topics"):
        if field not in item:
            raise ValueError(f"'lectures[{index}].{field}' is required.")
    title = _require_text(item["lecture_title"], f"lectures[{index}].lecture_title")
    for optional_field in ("source_document", "node_id"):
        if optional_field in item:
            _require_text(
                item[optional_field],
                f"lectures[{index}].{optional_field}",
                allow_empty=True,
            )
    outcomes = _string_list(
        item["learning_outcomes"], f"lectures[{index}].learning_outcomes"
    )
    topics = item["topics"]
    if not isinstance(topics, list):
        raise ValueError(f"'lectures[{index}].topics' must be an array.")
    for topic_index, raw_topic in enumerate(topics):
        topic = _require_mapping(
            raw_topic, f"lectures[{index}].topics[{topic_index}]"
        )
        _require_text(
            topic.get("topic"),
            f"lectures[{index}].topics[{topic_index}].topic",
        )
        _string_list(
            topic.get("subtopics"),
            f"lectures[{index}].topics[{topic_index}].subtopics",
        )
    lecture_no = item["lecture_no"]
    if (
        lecture_no is None
        or isinstance(lecture_no, bool)
        or not isinstance(lecture_no, (int, str))
        or isinstance(lecture_no, str) and not lecture_no.strip()
    ):
        raise ValueError(
            f"'lectures[{index}].lecture_no' must be a non-empty string or integer."
        )
    bloom_level = item.get("bloom_level")
    if bloom_level is not None and not isinstance(bloom_level, str):
        raise ValueError(
            f"'lectures[{index}].bloom_level' must be a Bloom level or null."
        )
    bloom_level = canonical_bloom_level(bloom_level)
    alignment = item.get("bloom_alignment")
    if alignment is not None:
        alignment = _require_mapping(
            alignment, f"lectures[{index}].bloom_alignment"
        )
        if not isinstance(alignment.get("is_aligned"), bool):
            raise ValueError(
                f"'lectures[{index}].bloom_alignment.is_aligned' must be boolean."
            )
        percent = alignment.get("alignment_percent")
        if percent is not None and (
            isinstance(percent, bool)
            or not isinstance(percent, int)
            or not 0 <= percent <= 100
        ):
            raise ValueError(
                f"'lectures[{index}].bloom_alignment.alignment_percent' "
                "must be an integer from 0 to 100 or null."
            )
    summary = item.get("summary", "")
    if not isinstance(summary, str):
        raise ValueError(f"'lectures[{index}].summary' must be a string.")
    return {
        **item,
        "lecture_title": title,
        "learning_outcomes": outcomes,
        "topics": topics,
        "bloom_level": bloom_level,
        "summary": summary,
    }


def _dominant_level(levels: list[Any]) -> str:
    """Utility: Select the most frequent Bloom level, preferring higher ties.

    Input: Bloom level values gathered from records.
    Output: The dominant level, or 'Not determined'.
    """
    counts = Counter(
        level for level in levels if isinstance(level, str) and level in _BLOOM_ORDER
    )
    if not counts:
        return "Not determined"
    return max(
        _BLOOM_ORDER,
        key=lambda level: (counts[level], _BLOOM_RANK[level.casefold()]),
    )


def _bloom_distribution(levels: list[Any]) -> dict[str, Any]:
    """Utility: Count Bloom levels and calculate percentages among classified items."""
    counts = Counter(
        level for level in levels if isinstance(level, str) and level in _BLOOM_ORDER
    )
    classified = sum(counts.values())
    percentages = {
        level: round(counts[level] * 100 / classified, 1) if classified else 0.0
        for level in _BLOOM_ORDER
    }
    return {
        "counts": {level: counts[level] for level in _BLOOM_ORDER},
        "percentages": percentages,
        "classified": classified,
        "unclassified": len(levels) - classified,
    }


def aggregate_course(data: dict[str, Any]) -> dict[str, Any]:
    """Aggregate normalized lecture summaries into a course report.

    Input: Version-1 mapping with course metadata and normalized lecture records.
    Output: Course summary mapping matching course_summary.schema.json plus a summary.
    """
    payload = _require_mapping(data, "input")
    _schema_version(payload)
    course = _require_mapping(payload.get("course"), "course")
    code = _require_text(course.get("course_code"), "course.course_code", True)
    title = _require_text(course.get("course_title"), "course.course_title")
    description = _require_text(
        course.get("course_description", ""), "course.course_description", True
    )
    raw_lectures = payload.get("lectures")
    if not isinstance(raw_lectures, list) or not raw_lectures:
        raise ValueError("'lectures' must be a non-empty array.")
    lectures = [
        _validate_lecture(lecture, index)
        for index, lecture in enumerate(raw_lectures)
    ]

    outcomes: list[str] = []
    topic_map: dict[str, dict[str, Any]] = {}
    included: list[dict[str, Any]] = []
    summaries: list[str] = []
    levels: list[Any] = []
    alignment_values: list[bool] = []
    for default_sequence, lecture in enumerate(lectures, start=1):
        outcomes.extend(lecture["learning_outcomes"])
        sequence = lecture["lecture_no"] or default_sequence
        included.append(
            {
                "lecture_no": sequence,
                "lecture_title": lecture["lecture_title"],
                "source_document": lecture.get("source_document", ""),
                "node_id": lecture.get("node_id", ""),
            }
        )
        if lecture["summary"]:
            summaries.append(lecture["summary"])
        levels.append(lecture.get("bloom_level"))
        alignment = lecture.get("bloom_alignment")
        if (
            isinstance(alignment, dict)
            and alignment.get("alignment_percent") is not None
        ):
            alignment_values.append(alignment["is_aligned"])
        for topic in lecture["topics"]:
            name = topic["topic"]
            entry = topic_map.setdefault(
                name.casefold(),
                {"topic": name, "subtopics": [], "covered_in_lectures": []},
            )
            entry["subtopics"].extend(topic["subtopics"])
            entry["covered_in_lectures"].append(sequence)

    topics = [
        {
            "topic": item["topic"],
            "subtopics": _deduplicate(item["subtopics"]),
            "covered_in_lectures": sorted(
                set(item["covered_in_lectures"]),
                key=lambda value: (
                    (0, value) if isinstance(value, int) else (1, value.casefold())
                ),
            ),
        }
        for item in topic_map.values()
    ]
    primary_level = _dominant_level(levels)
    alignment_available = bool(alignment_values)
    aligned = alignment_available and all(alignment_values)
    course_summary = (
        f"{title} aggregates {len(lectures)} lecture(s). "
        + " ".join(_deduplicate(summaries))
    ).strip()
    return {
        "course_title": title,
        "course_code": code,
        "course_description": description,
        "total_lectures_aggregated": len(lectures),
        "overall_learning_outcomes": _deduplicate(outcomes),
        "course_topics": topics,
        "course_bloom_distribution": {
            **_bloom_distribution(levels),
            "total_lectures": len(lectures),
        },
        "overall_bloom_alignment": {
            "primary_level": primary_level,
            "is_aligned": aligned,
            "alignment_summary": (
                "Alignment is estimated from recognized action verbs in topic and "
                "subtopic descriptions. Unclassified descriptions are excluded from "
                "the percentage; lecturer review is required."
                if alignment_available
                else "No topic or subtopic descriptions contained recognized action "
                "verbs, so alignment could not be estimated. Lecturer review is required."
            ),
        },
        "lectures_included": included,
        "summary": course_summary,
    }


def _course_summary_for_school(course: dict[str, Any]) -> dict[str, Any]:
    """Utility: Resolve school-level fields from a course input.

    Input: Course mapping with lecture records, a course report, or outcomes.
    Output: Normalized outcomes, Bloom level, and alignment flag.
    """
    raw_lectures = course.get("lectures")
    if raw_lectures is not None:
        if not isinstance(raw_lectures, list):
            raise ValueError("Each course 'lectures' value must be an array.")
        if raw_lectures:
            normalized = aggregate_course(
                {
                    "schema_version": _SCHEMA_VERSION,
                    "course": {
                        "course_code": course["course_code"],
                        "course_title": course["course_title"],
                        "course_description": course.get("course_description", ""),
                    },
                    "lectures": raw_lectures,
                }
            )
            return {
                "learning_outcomes": normalized["overall_learning_outcomes"],
                "bloom_level": normalized["overall_bloom_alignment"]["primary_level"],
                "is_bloom_aligned": normalized["overall_bloom_alignment"]["is_aligned"],
            }
    stored = course.get("course_summary")
    if stored is not None:
        stored = _require_mapping(stored, "course.course_summary")
        outcomes = _string_list(
            stored.get("overall_learning_outcomes", []),
            "course.course_summary.overall_learning_outcomes",
        )
        bloom = _require_mapping(
            stored.get("overall_bloom_alignment", {}),
            "course.course_summary.overall_bloom_alignment",
        )
        level = bloom.get("primary_level", "Not determined")
        aligned = bloom.get("is_aligned", False)
    else:
        if "learning_outcomes" not in course:
            raise ValueError(
                "Each course must provide 'lectures', 'course_summary', "
                "or course-level 'learning_outcomes'."
            )
        outcomes = _string_list(
            course.get("learning_outcomes", []),
            "course.learning_outcomes",
        )
        level = course.get("bloom_level", "Not determined")
        aligned = course.get("is_bloom_aligned", False)
    if not isinstance(level, str):
        raise ValueError("Course Bloom level must be a string.")
    if not isinstance(aligned, bool):
        raise ValueError("Course alignment must be a boolean.")
    return {
        "learning_outcomes": outcomes,
        "bloom_level": canonical_bloom_level(level) or "Not determined",
        "is_bloom_aligned": aligned,
    }


def aggregate_school(data: dict[str, Any]) -> dict[str, Any]:
    """Aggregate course summaries or lecture inputs into a school report.

    Input: Version-1 mapping with school metadata and course records. Courses may
    provide normalized lectures or an existing course_summary report.
    Output: School summary mapping matching school_summary.schema.json.
    """
    payload = _require_mapping(data, "input")
    _schema_version(payload)
    school = _require_mapping(payload.get("school"), "school")
    university = _require_text(
        school.get("university_name", ""), "school.university_name", True
    )
    school_title = _require_text(school.get("school_name"), "school.school_name")
    own_outcomes = _string_list(
        school.get("school_learning_outcomes", []),
        "school.school_learning_outcomes",
    )
    courses = payload.get("courses")
    if not isinstance(courses, list) or not courses:
        raise ValueError("'courses' must be a non-empty array.")

    outcomes = list(own_outcomes)
    overview: list[dict[str, Any]] = []
    course_levels: list[str | None] = []
    for index, raw_course in enumerate(courses):
        course = _require_mapping(raw_course, f"courses[{index}]")
        code = _require_text(
            course.get("course_code"), f"courses[{index}].course_code", True
        )
        title = _require_text(
            course.get("course_title"), f"courses[{index}].course_title"
        )
        lecturer = course.get("assigned_lecturer")
        if lecturer is not None and not isinstance(lecturer, str):
            raise ValueError(f"'courses[{index}].assigned_lecturer' must be a string or null.")
        values = _course_summary_for_school(course)
        outcomes.extend(values["learning_outcomes"])
        level = values["bloom_level"]
        if level not in _BLOOM_ORDER:
            level = "Not determined"
        course_levels.append(level if level in _BLOOM_ORDER else None)
        overview.append(
            {
                "course_code": code,
                "course_title": title,
                "assigned_lecturer": lecturer,
                "bloom_level": level,
                "is_bloom_aligned": values["is_bloom_aligned"],
            }
        )
    distribution = {
        **_bloom_distribution(course_levels),
        "total_courses": len(courses),
    }

    return {
        "university_name": university,
        "school_name": school_title,
        "date_created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "school_learning_outcomes": _deduplicate(outcomes),
        "courses_overview": overview,
        "school_bloom_distribution": distribution,
    }


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid JSON in {path} at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    return _require_mapping(value, "input")


def main(argv: list[str] | None = None) -> int:
    """Run course or school aggregation from a JSON input file.

    Input: CLI arguments containing aggregation type, input path, and output path.
    Output: Zero on success; writes the aggregated JSON report."""
    parser = argparse.ArgumentParser(
        description="Aggregate external lecture summaries into course or school reports."
    )
    parser.add_argument("level", choices=("course", "school"))
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        source = _load_json(args.input)
        result = (
            aggregate_course(source)
            if args.level == "course"
            else aggregate_school(source)
        )
        output_path = args.output
        encoded = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
        if output_path:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(encoded, encoding="utf-8")
            print(f"Wrote {args.level} aggregation to {output_path}")
        else:
            print(encoded, end="")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

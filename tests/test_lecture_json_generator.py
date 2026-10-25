from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
import sys
import tempfile
from typing import Any
import unittest
from unittest.mock import patch

from backend_tools.LectureJsonGenerator import (
    _generate_with_openrouter,
    generate_lecture_json,
    main,
    validate_generated_course,
)
from backend_tools.normalizer import normalize_raw_ai_response


def _valid_outline() -> dict[str, Any]:
    topics = [
        {
            "topic": f"Topic {index}",
            "subtopics": [
                f"Subtopic {subindex}" for subindex in range(count)
            ],
        }
        for index, count in enumerate((2, 1, 2, 1, 5))
    ]
    paths = [
        "course_title",
        "course_code",
        "lecture_no",
        "lecture_title",
        "bloom_level.level",
        *(f"learning_outcomes[{index}]" for index in range(5)),
    ]
    for index, topic in enumerate(topics):
        paths.append(f"topics[{index}].topic")
        paths.extend(
            f"topics[{index}].subtopics[{subindex}]"
            for subindex in range(len(topic["subtopics"]))
        )

    return {
        "course_title": "Computer Science",
        "lecture_title": "Introduction to Computer Science",
        "course_code": "CS101",
        "lecture_no": 1,
        "learning_outcomes": [f"Outcome {index}" for index in range(5)],
        "topics": topics,
        "bloom_level": {
            "level": "Understand",
            "bloom_description": "Explain concepts.",
        },
        "provenance": [
            {
                "field": path,
                "status": "inferred",
                "evidence": [
                    {"source": "paragraph:1", "quote": "Computer Science"}
                ],
            }
            for path in paths
        ],
    }


class LectureJsonGeneratorTests(unittest.TestCase):
    def test_openrouter_request_uses_api_key_as_bearer_token(self) -> None:
        response_body = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(_valid_outline()),
                    }
                }
            ]
        }
        with patch(
            "backend_tools.LectureJsonGenerator.urlopen",
            return_value=BytesIO(json.dumps(response_body).encode("utf-8")),
        ) as urlopen:
            _generate_with_openrouter(
                {"paragraph:1": "Computer Science"},
                model="openrouter/free",
                api_key="test-key",
                timeout=1,
                max_input_characters=1000,
                schema={},
            )

        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key")

    def test_cli_renders_course_outline_with_shared_report_renderer(self) -> None:
        outline = _valid_outline()
        with tempfile.TemporaryDirectory() as temporary_directory:
            input_path = Path(temporary_directory) / "lecture.pdf"
            input_path.touch()
            output_path = Path(temporary_directory) / "outline.json"
            pdf_path = Path(temporary_directory) / "outline.pdf"
            with (
                patch.object(
                    sys,
                    "argv",
                    [
                        "backend_tools.LectureJsonGenerator",
                        str(input_path),
                        "--output",
                        str(output_path),
                        "--pdf-output",
                        str(pdf_path),
                    ],
                ),
                patch(
                    "backend_tools.LectureJsonGenerator.generate_lecture_json",
                    return_value=outline,
                ),
                patch("backend_tools.LectureJsonGenerator.render_pdf") as render_pdf,
            ):
                result = main()

            self.assertEqual(result, 0)
            self.assertEqual(json.loads(output_path.read_text(encoding="utf-8")), outline)
            render_pdf.assert_called_once()
            self.assertEqual(render_pdf.call_args.args[0], pdf_path)
            self.assertEqual(
                render_pdf.call_args.args[3][0],
                ("Learning Outcomes", outline["learning_outcomes"]),
            )

    def test_creates_grounded_suggestion_when_model_returns_no_outcomes(self) -> None:
        outline = _valid_outline()
        outline["learning_outcomes"] = []
        outline["provenance"] = [
            item
            for item in outline["provenance"]
            if not item["field"].startswith("learning_outcomes")
        ]
        outline["provenance"].append(
            {
                "field": "learning_outcomes",
                "status": "unknown",
                "evidence": [],
            }
        )
        with tempfile.TemporaryDirectory() as temporary_directory:
            input_path = Path(temporary_directory) / "lecture.json"
            input_path.write_text(
                json.dumps(
                    {
                        "source": "lecture.json",
                        "content": [
                            {
                                "type": "paragraph",
                                "text": (
                                    "Computer Science course. "
                                    "Tuples are immutable ordered sequences."
                                ),
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with patch(
                "backend_tools.LectureJsonGenerator._generate_with_openrouter",
                return_value=outline,
            ):
                result = generate_lecture_json(
                    input_path,
                    allow_remote=True,
                    openrouter_api_key="test-key",
                )

        self.assertEqual(
            result["learning_outcomes"],
            ["Describe the key ideas of Topic 0."],
        )
        self.assertEqual(
            result["provenance"][-1],
            {
                "field": "learning_outcomes[0]",
                "status": "inferred",
                "evidence": [
                    {
                        "source": "paragraph:1",
                        "quote": "Computer Science",
                    }
                ],
            },
        )

    def test_retries_invalid_provenance_paths_with_exact_expected_paths(self) -> None:
        valid_outline = _valid_outline()
        invalid_outline = {
            **valid_outline,
            "provenance": [
                {
                    "field": "Computer Science",
                    "status": "explicit",
                    "evidence": [
                        {"source": "paragraph:1", "quote": "Computer Science"}
                    ],
                }
            ],
        }
        responses = iter((invalid_outline, valid_outline))

        def response_for_attempt(
            source_material: dict[str, str],
            **kwargs: Any,
        ) -> dict[str, object]:
            self.assertTrue(source_material)
            self.assertIsNotNone(kwargs["schema"])
            return next(responses)

        with tempfile.TemporaryDirectory() as temporary_directory:
            input_path = Path(temporary_directory) / "lecture.json"
            input_path.write_text(
                json.dumps(
                    {
                        "source": "lecture.json",
                        "content": [
                            {
                                "type": "paragraph",
                                "text": "Computer Science lecture material.",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with patch(
                "backend_tools.LectureJsonGenerator._generate_with_openrouter",
                side_effect=response_for_attempt,
            ) as generate:
                result = generate_lecture_json(
                    input_path,
                    allow_remote=True,
                    openrouter_api_key="test-key",
                )

        self.assertEqual(len(generate.call_args_list), 2)
        correction_prompt = generate.call_args_list[1].kwargs["correction_prompt"]
        self.assertNotIn('"bloom_level.bloom_description"', correction_prompt)
        self.assertIn('"topics[4].subtopics[4]"', correction_prompt)
        retry_schema = generate.call_args_list[1].kwargs["schema"]
        provenance_schema = retry_schema["properties"]["provenance"]
        expected_paths = sorted(
            [
                "course_title",
                "course_code",
                "lecture_no",
                "lecture_title",
                "bloom_level.level",
                *(f"learning_outcomes[{index}]" for index in range(5)),
                *(
                    f"topics[{topic_index}].topic"
                    for topic_index in range(5)
                ),
                *(
                    f"topics[{topic_index}].subtopics[{subtopic_index}]"
                    for topic_index, count in enumerate((2, 1, 2, 1, 5))
                    for subtopic_index in range(count)
                ),
            ]
        )
        self.assertEqual(
            provenance_schema["items"]["properties"]["field"]["enum"],
            [*expected_paths, "", None],
        )
        self.assertNotIn("minItems", provenance_schema)
        self.assertNotIn("maxItems", provenance_schema)
        self.assertEqual(result["provenance"], valid_outline["provenance"])

    def test_missing_and_null_provenance_are_allowed(self) -> None:
        outline = _valid_outline()
        outline["provenance"] = [
            item
            for item in outline["provenance"]
            if item["field"] not in {"learning_outcomes[0]", "topics[3].subtopics[0]"}
        ]
        source_material = {"paragraph:1": "Computer Science"}

        validate_generated_course(outline, source_material)

        outline["provenance"] = None
        validate_generated_course(outline, source_material)

        outline["provenance"] = [
            {"field": None, "status": None, "evidence": None}
        ]
        validate_generated_course(outline, source_material)

        del outline["provenance"]
        validate_generated_course(outline, source_material)

    def test_normalize_raw_ai_response_maps_document_filename_to_source_id(self) -> None:
        source_material = {
            "document:metadata": "source: lecture_4.pdf\nAdditional context",
            "page:1": "The lecture introduces scope in Python.",
        }
        raw_response = json.dumps(
            {
                "course_title": "Introduction to Computer Science and Programming in Python",
                "provenance": [
                    {
                        "field": "course_title",
                        "status": "inferred",
                        "evidence": [
                            {
                                "source": "lecture_4.pdf",
                                "quote": "Introduction to Computer Science and Programming in Python",
                            }
                        ],
                    }
                ],
            }
        )

        normalized = normalize_raw_ai_response(raw_response, source_material)

        self.assertEqual(
            normalized["provenance"][0]["evidence"][0]["source"],
            "document:metadata",
        )

    def test_normalize_raw_ai_response_canonicalizes_bloom_aliases(self) -> None:
        outline = _valid_outline()
        outline["bloom_level"]["level"] = "Analysis"

        normalized = normalize_raw_ai_response(json.dumps(outline))

        self.assertEqual(normalized["bloom_level"]["level"], "Analyze")
        self.assertEqual(
            normalized["bloom_level"]["bloom_description"],
            "Break information into parts and examine relationships or evidence.",
        )

    def test_normalize_raw_ai_response_marks_unknown_bloom_level_undetermined(self) -> None:
        outline = _valid_outline()
        outline["bloom_level"]["level"] = "Not explained"
        normalized = normalize_raw_ai_response(json.dumps(outline))

        self.assertIsNone(normalized["bloom_level"]["level"])
        self.assertEqual(
            next(
                item
                for item in normalized["provenance"]
                if item["field"] == "bloom_level.level"
            ),
            {
                "field": "bloom_level.level",
                "status": "unknown",
                "evidence": [],
            },
        )

    def test_normalize_raw_ai_response_merges_duplicate_paths_and_page_aliases(self) -> None:
        outline = _valid_outline()
        duplicate_entry = next(
            item
            for item in outline["provenance"]
            if item["field"] == "course_title"
        )
        duplicate_entry["evidence"] = [
            {"source": "page 25", "quote": "Computer Science"}
        ]
        outline["provenance"] = [
            item
            for item in outline["provenance"]
            if item["field"]
            not in {
                "course_code",
                "course_title",
                "learning_outcomes[0]",
                "topics[0].topic",
            }
        ] + [duplicate_entry.copy() for _ in range(19)]
        source_material = {
            "paragraph:1": json.dumps(outline),
            "page:25": "Computer Science",
        }

        normalized = normalize_raw_ai_response(
            json.dumps(outline),
            source_material,
        )
        validate_generated_course(normalized, source_material)

        course_title_entries = [
            item
            for item in normalized["provenance"]
            if item["field"] == "course_title"
        ]
        self.assertEqual(len(course_title_entries), 1)
        self.assertEqual(
            course_title_entries[0]["evidence"],
            [{"source": "page:25", "quote": "Computer Science"}],
        )
        self.assertFalse(
            any(
                item["field"] == "bloom_level.bloom_description"
                for item in normalized["provenance"]
            )
        )
        for field in ("course_code", "learning_outcomes[0]", "topics[0].topic"):
            self.assertTrue(
                any(item["field"] == field for item in normalized["provenance"])
            )

    def test_persistent_provenance_error_saves_both_raw_responses(self) -> None:
        valid_outline = _valid_outline()
        invalid_outline = {
            **valid_outline,
            "provenance": [
                {
                    "field": "Computer Science",
                    "status": "explicit",
                    "evidence": [
                        {"source": "paragraph:1", "quote": "Computer Science"}
                    ],
                }
            ],
        }
        raw_response = json.dumps(invalid_outline)

        def invalid_response(*args: Any, **kwargs: Any) -> dict[str, Any]:
            self.assertTrue(args[0])
            raw_responses = kwargs["raw_responses"]
            raw_responses.append(raw_response)
            return invalid_outline

        with tempfile.TemporaryDirectory() as temporary_directory:
            input_path = Path(temporary_directory) / "lecture.json"
            input_path.write_text(
                json.dumps(
                    {
                        "source": "lecture.json",
                        "content": [
                            {
                                "type": "paragraph",
                                "text": "Computer Science lecture material.",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            debug_path = Path(temporary_directory) / "reports" / "model-output.json"
            with patch(
                "backend_tools.LectureJsonGenerator._generate_with_openrouter",
                side_effect=invalid_response,
            ):
                with self.assertRaisesRegex(
                    ValueError,
                    "Model responses saved to",
                ) as error:
                    generate_lecture_json(
                        input_path,
                        allow_remote=True,
                        openrouter_api_key="test-key",
                        debug_output_path=debug_path,
                    )

            diagnostic = json.loads(debug_path.read_text(encoding="utf-8"))

        self.assertIn(str(debug_path), str(error.exception))
        self.assertEqual(diagnostic["provider"], "openrouter")
        self.assertEqual(len(diagnostic["attempts"]), 2)
        for attempt in diagnostic["attempts"]:
            self.assertEqual(attempt["raw_response"], raw_response)
            self.assertIn("Invalid provenance field paths", attempt["validation_error"])


if __name__ == "__main__":
    unittest.main()

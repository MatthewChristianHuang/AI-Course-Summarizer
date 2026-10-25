from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend_tools.aggregation import aggregate_course, aggregate_school, main
from backend_tools.normalizer import canonical_bloom_level


class AggregationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.lecture_one = {
            "lecture_no": 1,
            "lecture_title": "Control Flow",
            "source_document": "lecture-1.pdf",
            "node_id": "lecture-1",
            "learning_outcomes": ["Explain conditional logic", "Use loops"],
            "topics": [
                {
                    "topic": "Control flow",
                    "subtopics": ["Conditionals", "Loops"],
                }
            ],
            "summary": "Introduces conditionals and loops.",
            "bloom_level": "Understand",
            "bloom_alignment": {
                "is_aligned": True,
                "alignment_percent": 100,
            },
        }
        self.lecture_two = {
            "lecture_no": 2,
            "lecture_title": "Iteration",
            "source_document": "lecture-2.pdf",
            "node_id": "lecture-2",
            "learning_outcomes": ["explain   conditional logic", "Trace a loop"],
            "topics": [
                {
                    "topic": "CONTROL FLOW",
                    "subtopics": ["Loops", "Nested loops"],
                }
            ],
            "summary": "Explores loop behavior.",
            "bloom_level": "Analyze",
            "bloom_alignment": {
                "is_aligned": False,
                "alignment_percent": 50,
            },
        }

    def test_course_aggregation_merges_lecture_data_deterministically(self) -> None:
        result = aggregate_course(
            {
                "schema_version": 1,
                "course": {
                    "course_code": "CS101",
                    "course_title": "Programming Fundamentals",
                    "course_description": "An introduction to programming.",
                },
                "lectures": [self.lecture_one, self.lecture_two],
            }
        )

        self.assertEqual(result["total_lectures_aggregated"], 2)
        self.assertEqual(
            result["overall_learning_outcomes"],
            ["Explain conditional logic", "Use loops", "Trace a loop"],
        )
        self.assertEqual(
            result["course_topics"],
            [
                {
                    "topic": "Control flow",
                    "subtopics": ["Conditionals", "Loops", "Nested loops"],
                    "covered_in_lectures": [1, 2],
                }
            ],
        )
        self.assertEqual(
            result["overall_bloom_alignment"]["primary_level"],
            "Analyze",
        )
        self.assertFalse(result["overall_bloom_alignment"]["is_aligned"])
        self.assertEqual(
            result["summary"],
            "Programming Fundamentals aggregates 2 lecture(s). "
            "Introduces conditionals and loops. Explores loop behavior.",
        )
        self.assertEqual(
            [item["lecture_title"] for item in result["lectures_included"]],
            ["Control Flow", "Iteration"],
        )
        self.assertEqual(
            set(result),
            {
                "course_title",
                "course_code",
                "course_description",
                "total_lectures_aggregated",
                "summary",
                "overall_learning_outcomes",
                "course_topics",
                "overall_bloom_alignment",
                "lectures_included",
            },
        )

    def test_course_aggregation_normalizes_bloom_level_aliases(self) -> None:
        result = aggregate_course(
            {
                "schema_version": 1,
                "course": {
                    "course_code": "CS101",
                    "course_title": "Programming Fundamentals",
                    "course_description": "",
                },
                "lectures": [
                    {**self.lecture_one, "bloom_level": "Understanding"},
                    {**self.lecture_two, "bloom_level": "Analysis"},
                ],
            }
        )

        self.assertEqual(
            result["overall_bloom_alignment"]["primary_level"],
            "Analyze",
        )
        self.assertEqual(canonical_bloom_level("Knowledge"), "Remember")
        self.assertEqual(canonical_bloom_level("Synthesis"), "Create")
        self.assertIsNone(canonical_bloom_level("not a Bloom level"))

    def test_school_aggregation_accepts_course_reports_without_lecture_records(
        self,
    ) -> None:
        result = aggregate_school(
            {
                "schema_version": 1,
                "school": {
                    "university_name": "Example University",
                    "school_name": "School of Computing",
                    "school_learning_outcomes": ["Design robust programs"],
                },
                "courses": [
                    {
                        "course_code": "CS101",
                        "course_title": "Programming Fundamentals",
                        "assigned_lecturer": "Dr Example",
                        "course_summary": {
                            "overall_learning_outcomes": [
                                "Explain conditional logic",
                                "Design robust programs",
                            ],
                            "overall_bloom_alignment": {
                                "primary_level": "Comprehension",
                                "is_aligned": True,
                            },
                        },
                    },
                    {
                        "course_code": "CS202",
                        "course_title": "Algorithms",
                        "assigned_lecturer": None,
                        "lectures": [self.lecture_two],
                    },
                ],
            }
        )

        self.assertEqual(
            result["school_learning_outcomes"],
            [
                "Design robust programs",
                "Explain conditional logic",
                "Trace a loop",
            ],
        )
        self.assertEqual(
            result["school_bloom_distribution"]["Understand"],
            1,
        )
        self.assertEqual(result["school_bloom_distribution"]["Analyze"], 1)
        self.assertEqual(
            [course["course_code"] for course in result["courses_overview"]],
            ["CS101", "CS202"],
        )

    def test_cli_reads_input_and_writes_json_output(self) -> None:
        input_data = {
            "schema_version": 1,
            "course": {
                "course_code": "CS101",
                "course_title": "Programming Fundamentals",
                "course_description": "",
            },
            "lectures": [self.lecture_one],
        }
        with tempfile.TemporaryDirectory() as temporary_directory:
            input_path = Path(temporary_directory) / "input.json"
            output_path = Path(temporary_directory) / "course-output.json"
            input_path.write_text(json.dumps(input_data), encoding="utf-8")

            with patch("builtins.print") as print_output:
                result = main(
                    [
                        "course",
                        str(input_path),
                        "--output",
                        str(output_path),
                    ]
                )

            self.assertEqual(result, 0)
            self.assertEqual(
                json.loads(output_path.read_text(encoding="utf-8"))[
                    "total_lectures_aggregated"
                ],
                1,
            )
            print_output.assert_called_once()

    def test_invalid_version_and_malformed_lecture_are_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "schema_version"):
            aggregate_course(
                {
                    "schema_version": True,
                    "course": {},
                    "lectures": [],
                }
            )

        with self.assertRaisesRegex(ValueError, "lecture_title"):
            aggregate_course(
                {
                    "schema_version": 1,
                    "course": {
                        "course_code": "CS101",
                        "course_title": "Programming",
                        "course_description": "",
                    },
                    "lectures": [{"lecture_no": 1}],
                }
            )


if __name__ == "__main__":
    unittest.main()

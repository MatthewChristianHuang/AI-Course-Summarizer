import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as app_module
from app import _node, create_app
from backend_tools.CourseOutcomeGenerator import (
    generate_course_learning_outcomes,
    generate_school_learning_outcomes,
)


class SchoolGenerationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.temporary_directory.name))
        self.app.config["TESTING"] = True
        self.store = self.app.extensions["local_store"]
        self.school = self.store.add_node(
            _node(
                "SCHOOL",
                "School of Testing",
                "SOT",
                None,
                "demo-admin",
                [],
                {"university_name": "Test University"},
                {"summary": None, "topics": []},
            )
        )
        self.course_with_report = self.store.add_node(
            _node(
                "COURSE",
                "Course One",
                "CS101",
                self.school["_id"],
                "demo-admin",
                ["demo-lecturer"],
                {"description": "First test course"},
                {
                    "summary": None,
                    "learning_outcomes": ["Apply concepts from course one."],
                    "topics": [],
                },
            )
        )
        self.course_without_report = self.store.add_node(
            _node(
                "COURSE",
                "Course Two",
                "CS102",
                self.school["_id"],
                "demo-admin",
                ["demo-lecturer"],
                {"description": "Second test course"},
                {"summary": None, "learning_outcomes": [], "topics": []},
            )
        )
        self.store.add_node(
            _node(
                "LECTURE",
                "Lecture 1: Course Two Outcomes",
                None,
                self.course_without_report["_id"],
                "demo-lecturer",
                [],
                {"sequence_number": 1, "source_filename": "lecture.pdf"},
                {
                    "learning_outcomes": ["Analyze evidence from course two."],
                    "lecture_title": "Course Two Outcomes",
                    "topics": [],
                    "bloom_level": "Analyze",
                },
            )
        )

        self.client = self.app.test_client()
        self.client.get("/")
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "demo-admin"
            self.csrf_token = browser_session["csrf_token"]

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def _post_aggregation(self, use_llm_outcomes: bool) -> object:
        return self.client.post(
            f"/schools/{self.school['_id']}/aggregate",
            data={
                "csrf_token": self.csrf_token,
                **({"use_llm_outcomes": "on"} if use_llm_outcomes else {}),
            },
        )

    def _confirm_report(
        self,
        response: object,
        outcomes: list[str] | None = None,
    ) -> object:
        review_url = response.headers["Location"]
        review = self.client.get(review_url)
        self.assertEqual(review.status_code, 200)
        data = {"csrf_token": self.csrf_token}
        if outcomes is not None:
            data["learning_outcomes"] = outcomes
        return self.client.post(review_url, data=data)

    def test_default_school_report_does_not_send_outcomes_to_llm(self) -> None:
        with (
            patch.object(app_module, "generate_school_learning_outcomes") as generate,
            patch.object(app_module, "render_pdf"),
        ):
            response = self._post_aggregation(use_llm_outcomes=False)
            finalized = self._confirm_report(
                response,
                ["Manually added school outcome."],
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(finalized.status_code, 302)
        generate.assert_not_called()
        report_path = self.store.reports_dir / f"{self.school['_id']}.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(
            report["overall_learning_outcomes"],
            ["Manually added school outcome."],
        )

    def test_opt_in_aggregates_course_outcomes_and_validates_report(self) -> None:
        outcomes = [f"School outcome {index}." for index in range(10)]
        with (
            patch.object(
                app_module,
                "generate_school_learning_outcomes",
                return_value=outcomes,
            ) as generate,
            patch.object(app_module, "render_pdf") as render,
        ):
            response = self._post_aggregation(use_llm_outcomes=True)
            finalized = self._confirm_report(
                response,
                ["Confirmed school outcome."],
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(finalized.status_code, 302)
        generate.assert_called_once_with(
            [
                "Apply concepts from course one.",
                "Analyze evidence from course two.",
            ],
            model=None,
        )
        report_path = self.store.reports_dir / f"{self.school['_id']}.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(
            report["overall_learning_outcomes"],
            ["Confirmed school outcome."],
        )
        stored_school = self.store.get_node(self.school["_id"])
        self.assertEqual(
            stored_school["parsed_data"]["school_summary"]["overall_learning_outcomes"],
            ["Confirmed school outcome."],
        )
        report_sections = render.call_args.args[3]
        self.assertIn(
            ("Overall School Learning Outcomes", ["Confirmed school outcome."]),
            report_sections,
        )
        self.assertIn(
            "Bloom Distribution by Course", [title for title, _ in report_sections]
        )

    def test_schema_rejects_invalid_llm_school_outcome_count(self) -> None:
        with (
            patch.object(
                app_module,
                "generate_school_learning_outcomes",
                return_value=["Too few outcomes."],
            ),
            patch.object(app_module, "render_pdf") as render,
        ):
            response = self._post_aggregation(use_llm_outcomes=True)

        self.assertEqual(response.status_code, 302)
        render.assert_not_called()
        self.assertFalse(
            (self.store.reports_dir / f"{self.school['_id']}.json").exists()
        )
        self.assertIsNone(self.store.get_node(self.school["_id"])["generated_pdf_url"])

    def test_school_generator_requests_school_level_outcomes(self) -> None:
        outcomes = [f"Outcome {index}." for index in range(10)]
        with patch(
            "backend_tools.CourseOutcomeGenerator._completion",
            return_value=json.dumps({"learning_outcomes": outcomes}),
        ) as completion:
            result = generate_school_learning_outcomes(
                ["Course outcome one."],
                openrouter_api_key="test-key",
            )

        self.assertEqual(result, outcomes)
        messages = completion.call_args.args[0]
        self.assertIn("school-level learning outcomes", messages[0]["content"])
        self.assertIn("COURSE LEARNING OUTCOMES", messages[1]["content"])
        self.assertIn("Course outcome one.", messages[1]["content"])

    def test_course_generator_keeps_lecture_to_course_scope(self) -> None:
        outcomes = [f"Course outcome {index}." for index in range(10)]
        with patch(
            "backend_tools.CourseOutcomeGenerator._completion",
            return_value=json.dumps({"learning_outcomes": outcomes}),
        ) as completion:
            result = generate_course_learning_outcomes(
                ["Lecture outcome one."],
                openrouter_api_key="test-key",
            )

        self.assertEqual(result, outcomes)
        messages = completion.call_args.args[0]
        self.assertIn("course-level learning outcomes", messages[0]["content"])
        self.assertIn("LECTURE LEARNING OUTCOMES", messages[1]["content"])
        self.assertIn("Lecture outcome one.", messages[1]["content"])


if __name__ == "__main__":
    unittest.main()

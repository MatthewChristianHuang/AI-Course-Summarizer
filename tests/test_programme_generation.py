import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as app_module
from app import _node, create_app
from backend_tools.CourseOutcomeGenerator import generate_programme_learning_outcomes


class ProgrammeGenerationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.temporary_directory.name))
        self.app.config["TESTING"] = True
        self.store = self.app.extensions["local_store"]
        self.school = self.store.add_node(
            _node(
                "SCHOOL",
                "Home School",
                "HOME",
                None,
                "demo-admin",
                [],
                {"university_name": "Test University"},
                {"summary": None, "topics": []},
            )
        )
        other_school = self.store.add_node(
            _node(
                "SCHOOL",
                "Other School",
                "OTHER",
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
                other_school["_id"],
                "demo-admin",
                ["demo-lecturer"],
                {"description": "First test course"},
                {
                    "summary": None,
                    "learning_outcomes": ["Apply concepts from course one."],
                    "topics": [],
                    "overall_bloom_level": "Apply",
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
        self.programme = self.store.add_node(
            _node(
                "PROGRAMME",
                "Test Programme",
                "TP",
                self.school["_id"],
                "demo-admin",
                [],
                {
                    "course_ids": [
                        self.course_with_report["_id"],
                        self.course_without_report["_id"],
                    ]
                },
                {"summary": None, "topics": []},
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
            f"/programmes/{self.programme['_id']}/aggregate",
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

    def test_opt_in_aggregates_cross_school_course_outcomes(self) -> None:
        outcomes = [f"Programme outcome {index}." for index in range(10)]
        with (
            patch.object(
                app_module,
                "generate_programme_learning_outcomes",
                return_value=outcomes,
            ) as generate,
            patch.object(app_module, "render_pdf") as render,
        ):
            response = self._post_aggregation(use_llm_outcomes=True)
            finalized = self._confirm_report(
                response,
                ["Confirmed programme outcome."],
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
        report_path = self.store.reports_dir / f"{self.programme['_id']}.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(
            report["overall_learning_outcomes"],
            ["Confirmed programme outcome."],
        )
        self.assertEqual(report["school_name"], "Home School")
        self.assertEqual(
            {course["course_code"] for course in report["courses_overview"]},
            {"CS101", "CS102"},
        )
        self.assertEqual(
            report["programme_bloom_distribution"]["total_courses"],
            2,
        )
        stored_programme = self.store.get_node(self.programme["_id"])
        self.assertEqual(
            stored_programme["parsed_data"]["programme_summary"][
                "overall_learning_outcomes"
            ],
            ["Confirmed programme outcome."],
        )
        report_sections = render.call_args.args[3]
        self.assertIn(
            ("Overall Programme Learning Outcomes", ["Confirmed programme outcome."]),
            report_sections,
        )
        self.assertIn(
            "Bloom Distribution by Course", [title for title, _ in report_sections]
        )

    def test_default_report_does_not_send_outcomes_to_llm(self) -> None:
        with (
            patch.object(
                app_module, "generate_programme_learning_outcomes"
            ) as generate,
            patch.object(app_module, "render_pdf"),
        ):
            response = self._post_aggregation(use_llm_outcomes=False)
            finalized = self._confirm_report(response)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(finalized.status_code, 302)
        generate.assert_not_called()
        report = json.loads(
            (self.store.reports_dir / f"{self.programme['_id']}.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertNotIn("overall_learning_outcomes", report)

    def test_schema_rejects_invalid_outcome_count(self) -> None:
        with (
            patch.object(
                app_module,
                "generate_programme_learning_outcomes",
                return_value=["Too few outcomes."],
            ),
            patch.object(app_module, "render_pdf") as render,
        ):
            response = self._post_aggregation(use_llm_outcomes=True)

        self.assertEqual(response.status_code, 302)
        render.assert_not_called()
        self.assertFalse(
            (self.store.reports_dir / f"{self.programme['_id']}.json").exists()
        )
        self.assertIsNone(
            self.store.get_node(self.programme["_id"])["generated_pdf_url"]
        )

    def test_adding_course_invalidates_programme_report(self) -> None:
        response = self._post_aggregation(use_llm_outcomes=False)
        self._confirm_report(response)
        added_course = self.store.add_node(
            _node(
                "COURSE",
                "Course Three",
                "CS103",
                self.school["_id"],
                "demo-admin",
                ["demo-lecturer"],
                {"description": "Third test course"},
                {"summary": None, "learning_outcomes": [], "topics": []},
            )
        )
        response = self.client.post(
            f"/programmes/{self.programme['_id']}/courses",
            data={
                "csrf_token": self.csrf_token,
                "course_id": added_course["_id"],
                "course_code": "CS103",
            },
        )

        self.assertEqual(response.status_code, 302)
        updated = self.store.get_node(self.programme["_id"])
        self.assertIn(added_course["_id"], updated["metadata"]["course_ids"])
        self.assertIsNone(updated["generated_pdf_url"])
        self.assertNotIn("programme_summary", updated["parsed_data"])
        self.assertFalse(
            (self.store.reports_dir / f"{self.programme['_id']}.json").exists()
        )

    def test_deleting_programme_course_removes_membership_and_report(self) -> None:
        def write_fake_pdf(path: Path, *_: object) -> None:
            path.write_bytes(b"test pdf")

        with patch.object(app_module, "render_pdf", side_effect=write_fake_pdf):
            response = self._post_aggregation(use_llm_outcomes=False)
            self._confirm_report(response)

        self.assertTrue(
            (self.store.reports_dir / f"{self.programme['_id']}.pdf").exists()
        )
        response = self.client.post(
            f"/courses/{self.course_with_report['_id']}/delete",
            data={"csrf_token": self.csrf_token},
        )

        self.assertEqual(response.status_code, 302)
        updated = self.store.get_node(self.programme["_id"])
        self.assertNotIn(
            self.course_with_report["_id"],
            updated["metadata"]["course_ids"],
        )
        self.assertIsNone(updated["generated_pdf_url"])
        self.assertNotIn("programme_summary", updated["parsed_data"])
        self.assertFalse(
            (self.store.reports_dir / f"{self.programme['_id']}.pdf").exists()
        )
        self.assertFalse(
            (self.store.reports_dir / f"{self.programme['_id']}.json").exists()
        )

    def test_programme_reports_are_admin_only(self) -> None:
        report_path = self.store.reports_dir / f"{self.programme['_id']}.json"
        report_path.write_text("{}", encoding="utf-8")
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "demo-lecturer"

        response = self.client.get(f"/reports/{self.programme['_id']}.json")
        self.assertEqual(response.status_code, 403)

    def test_programme_generator_requests_programme_level_outcomes(self) -> None:
        outcomes = [f"Outcome {index}." for index in range(10)]
        with patch(
            "backend_tools.CourseOutcomeGenerator._completion",
            return_value=json.dumps({"learning_outcomes": outcomes}),
        ) as completion:
            result = generate_programme_learning_outcomes(
                ["Course outcome one."],
                openrouter_api_key="test-key",
            )

        self.assertEqual(result, outcomes)
        messages = completion.call_args.args[0]
        self.assertIn("programme-level learning outcomes", messages[0]["content"])
        self.assertIn("COURSE LEARNING OUTCOMES", messages[1]["content"])
        self.assertIn("Course outcome one.", messages[1]["content"])


if __name__ == "__main__":
    unittest.main()

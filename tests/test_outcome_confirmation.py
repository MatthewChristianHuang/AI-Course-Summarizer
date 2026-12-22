import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as app_module
from app import (
    _confirmed_learning_outcomes,
    _highest_bloom_level,
    _learning_outcome_assessments,
    _node,
    create_app,
)


class OutcomeConfirmationTests(unittest.TestCase):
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
        self.course = self.store.add_node(
            _node(
                "COURSE",
                "Course One",
                "CS101",
                self.school["_id"],
                "demo-admin",
                ["demo-lecturer"],
                {"description": "Test course"},
                {"summary": None, "learning_outcomes": [], "topics": []},
            )
        )
        self.client = self.app.test_client()
        self.client.get("/")
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "demo-lecturer"
            self.csrf_token = browser_session["csrf_token"]

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_assessments_follow_outcomes_when_the_list_is_edited(self) -> None:
        first = "Evaluate evidence from a case study."
        removed = "Create a model from the observed data."
        outline = {
            "learning_outcomes": [first, removed],
            "learning_outcome_assessments": [
                {"learning_outcome": first, "bloom_level": "Evaluate"},
                {"learning_outcome": removed, "bloom_level": "Create"},
            ],
            "provenance": [
                {
                    "field": "learning_outcomes[0]",
                    "status": "explicit",
                    "evidence": [{"source": "page:1", "quote": first}],
                },
                {"field": "learning_outcomes[1]", "status": "inferred", "evidence": []},
            ],
        }

        outcomes, origins, assessments, provenance = _confirmed_learning_outcomes(
            outline,
            [first, "Describe a user-authored outcome."],
        )

        self.assertEqual(origins, ["Source-stated", "Generated"])
        self.assertEqual(
            assessments,
            [
                {"learning_outcome": first, "bloom_level": "Evaluate"},
                {
                    "learning_outcome": "Describe a user-authored outcome.",
                    "bloom_level": None,
                },
            ],
        )
        self.assertEqual(_highest_bloom_level(assessments), "Evaluate")
        self.assertEqual(
            [item["field"] for item in provenance],
            ["learning_outcomes[0]"],
        )
        self.assertEqual(
            _learning_outcome_assessments(
                [removed, first], outline["learning_outcome_assessments"]
            ),
            [
                {"learning_outcome": removed, "bloom_level": "Create"},
                {"learning_outcome": first, "bloom_level": "Evaluate"},
            ],
        )
        self.assertEqual(outcomes, [first, "Describe a user-authored outcome."])

    def test_lecture_outcome_edits_are_saved_before_bloom_summary(self) -> None:
        source_outcome = "Evaluate evidence from a case study."
        generated_outcome = "Create a model from the observed data."
        new_outcome = "Describe a user-authored outcome."
        draft_id = self.store.new_id()
        upload_name = f"{draft_id}.pdf"
        (self.store.uploads_dir / upload_name).write_bytes(b"test pdf")
        self.store.add_draft(
            draft_id,
            {
                "created_by": "demo-lecturer",
                "course_id": self.course["_id"],
                "upload_filename": upload_name,
                "source_filename": "lecture.pdf",
                "course_description": "Test course",
                "outline": {
                    "lecture_title": "Test Lecture",
                    "lecture_no": 1,
                    "learning_outcomes": [source_outcome, generated_outcome],
                    "learning_outcome_assessments": [
                        {
                            "learning_outcome": source_outcome,
                            "bloom_level": "Evaluate",
                        },
                        {
                            "learning_outcome": generated_outcome,
                            "bloom_level": "Create",
                        },
                    ],
                    "topics": [{"topic": "Testing", "subtopics": []}],
                    "bloom_level": {
                        "level": "Create",
                        "bloom_description": "Create level.",
                    },
                    "provenance": [
                        {
                            "field": "learning_outcomes[0]",
                            "status": "explicit",
                            "evidence": [
                                {"source": "page:1", "quote": source_outcome}
                            ],
                        },
                        {
                            "field": "learning_outcomes[1]",
                            "status": "inferred",
                            "evidence": [],
                        },
                    ],
                },
            },
        )

        with patch.object(app_module, "render_pdf"):
            response = self.client.post(
                f"/lectures/drafts/{draft_id}/outcomes",
                data={
                    "csrf_token": self.csrf_token,
                    "learning_outcomes": [source_outcome, new_outcome],
                },
            )

        self.assertEqual(response.status_code, 302)
        lecture = next(
            node
            for node in self.store.list_nodes("LECTURE")
            if node["parent_id"] == self.course["_id"]
        )
        parsed = lecture["parsed_data"]
        self.assertEqual(parsed["learning_outcomes"], [source_outcome, new_outcome])
        self.assertEqual(
            parsed["learning_outcome_assessments"],
            [
                {"learning_outcome": source_outcome, "bloom_level": "Evaluate"},
                {"learning_outcome": new_outcome, "bloom_level": None},
            ],
        )
        self.assertEqual(parsed["learning_outcome_origins"], ["Source-stated", "Generated"])
        self.assertEqual(parsed["bloom_level"], "Evaluate")
        self.assertEqual(
            [
                item["field"]
                for item in parsed["lecture_outline"]["provenance"]
                if item.get("field", "").startswith("learning_outcomes[")
            ],
            ["learning_outcomes[0]"],
        )

    def test_course_report_is_not_saved_until_outcomes_are_confirmed(self) -> None:
        self.store.add_node(
            _node(
                "LECTURE",
                "Lecture 1: Testing",
                None,
                self.course["_id"],
                "demo-lecturer",
                [],
                {"sequence_number": 1, "source_filename": "lecture.pdf"},
                {
                    "learning_outcomes": ["Apply testing methods."],
                    "lecture_title": "Testing",
                    "topics": [],
                    "bloom_level": "Apply",
                },
            )
        )
        initial = self.client.post(
            f"/courses/{self.course['_id']}/aggregate",
            data={"csrf_token": self.csrf_token},
        )
        self.assertEqual(initial.status_code, 302)
        self.assertFalse(
            (self.store.reports_dir / f"{self.course['_id']}.json").exists()
        )

        review_url = initial.headers["Location"]
        self.assertEqual(self.client.get(review_url).status_code, 200)
        with patch.object(app_module, "render_pdf"):
            finalized = self.client.post(
                review_url,
                data={
                    "csrf_token": self.csrf_token,
                    "learning_outcomes": ["User-confirmed course outcome."],
                },
            )

        self.assertEqual(finalized.status_code, 302)
        report = json.loads(
            (self.store.reports_dir / f"{self.course['_id']}.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            report["overall_learning_outcomes"],
            ["User-confirmed course outcome."],
        )
        self.assertEqual(
            self.store.get_node(self.course["_id"])["parsed_data"]["learning_outcomes"],
            ["User-confirmed course outcome."],
        )


if __name__ == "__main__":
    unittest.main()

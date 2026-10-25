from __future__ import annotations

import json
from io import BytesIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import _alignment, create_app
from backend_tools.DocumentParser import extract_document
from backend_tools.local_store import LocalStore


_OUTLINE = {
    "course_title": "Programming Fundamentals",
    "lecture_title": "Control Flow and Decision Making",
    "course_code": "CS101",
    "lecture_no": 1,
    "learning_outcomes": ["Explain a program's control flow"],
    "topics": [
        {
            "topic": "Control flow",
            "subtopics": ["Sequence", "Selection"],
        }
    ],
    "bloom_level": {
        "level": "Understand",
        "bloom_description": "Explain how instructions are executed.",
    },
    "source_document": "lecture.txt",
    "provenance": [
        {
            "field": "learning_outcomes[0]",
            "status": "inferred",
            "evidence": [
                {"source": "paragraph:1", "quote": "Control flow in a program"}
            ],
        }
    ],
}


class AppWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.app = create_app(Path(self.temp_dir.name))
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()

    def csrf(self) -> str:
        self.client.get("/")
        with self.client.session_transaction() as browser_session:
            return browser_session["csrf_token"]

    def post(self, path: str, data: dict[str, str], **kwargs: object):
        payload = {"csrf_token": self.csrf(), **data}
        return self.client.post(path, data=payload, **kwargs)

    def test_dashboard_shows_upload_status_and_elapsed_timer(self) -> None:
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"data-processing-status", response.data)
        self.assertIn(b"data-processing-timer", response.data)

    def test_upload_failure_surfaces_local_model_diagnostic_path(self) -> None:
        diagnostic_path = (
            Path(self.temp_dir.name) / "reports" / "model-output.json"
        )
        with patch(
            "app.generate_lecture_json",
            side_effect=ValueError(
                f"Model responses saved to {diagnostic_path}."
            ),
        ) as generate:
            response = self.client.post(
                "/lectures/upload",
                data={
                    "csrf_token": self.csrf(),
                    "course_id": "",
                    "course_description": "",
                    "file": (BytesIO(b"lecture content"), "lecture.txt"),
                },
                content_type="multipart/form-data",
                follow_redirects=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(str(diagnostic_path).encode(), response.data)
        self.assertEqual(
            generate.call_args.kwargs["debug_output_path"].parent,
            (Path(self.temp_dir.name) / "reports").resolve(),
        )

    def create_school_and_course(self) -> tuple[str, str]:
        response = self.post(
            "/switch-role",
            {"user_id": "demo-admin"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        response = self.post(
            "/schools",
            {
                "university_name": "Example University",
                "name": "School of Computing",
                "code": "SOC",
                "learning_outcomes": "Design reliable software",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        school = self.app.extensions["local_store"].list_nodes("SCHOOL")[0]
        response = self.post(
            f"/schools/{school['_id']}/courses",
            {
                "name": "Programming Fundamentals",
                "code": "CS101",
                "description": "An introduction to programming.",
                "assigned_user_ids": "demo-lecturer",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        course = self.app.extensions["local_store"].list_nodes("COURSE")[0]
        return school["_id"], course["_id"]

    def test_role_workflow_upload_move_and_generate_aggregations(self) -> None:
        school_id, course_id = self.create_school_and_course()
        self.post(
            "/switch-role",
            {"user_id": "demo-lecturer"},
            follow_redirects=True,
        )

        with patch("app.generate_lecture_json", return_value=_OUTLINE):
            response = self.client.post(
                "/lectures/upload",
                data={
                    "csrf_token": self.csrf(),
                    "course_id": "",
                    "course_description": "An introduction to programming.",
                    "file": (BytesIO(b"lecture content"), "lecture.txt"),
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 302)
        draft_id = response.location.split("/")[-2]
        outcomes_url = f"/lectures/drafts/{draft_id}/outcomes"
        outcomes_page = self.client.get(outcomes_url)
        self.assertEqual(outcomes_page.status_code, 200)
        self.assertIn(b"Explain a program&#39;s control flow", outcomes_page.data)
        response = self.post(
            outcomes_url,
            {"manual_outcomes": "Explain the flow of a program"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        lecture = self.app.extensions["local_store"].list_nodes("LECTURE")[0]
        self.assertIsNone(lecture["parent_id"])
        self.assertEqual(
            lecture["parsed_data"]["learning_outcomes"],
            ["Explain the flow of a program"],
        )
        self.assertEqual(
            lecture["parsed_data"]["lecture_title"],
            "Control Flow and Decision Making",
        )
        self.assertEqual(
            lecture["parsed_data"]["bloom_alignment"]["alignment_percent"],
            None,
        )
        self.assertEqual(
            lecture["parsed_data"]["topics"][0]["topic_alignment"]["alignment"],
            "unassessed",
        )
        self.assertEqual(
            lecture["parsed_data"]["lecture_outline"]["bloom_level"][
                "bloom_description"
            ],
            "Explain ideas or concepts in one's own words.",
        )
        self.assertEqual(
            lecture["parsed_data"]["lecture_outline"]["provenance"][-1]["status"],
            "explicit",
        )
        self.assertIsNone(
            self.app.extensions["local_store"].get_draft(draft_id)
        )
        persisted_store = LocalStore(Path(self.temp_dir.name))
        self.assertIsNotNone(persisted_store.get_node(lecture["_id"]))
        lecture_pdf = Path(self.temp_dir.name) / "reports" / f"{lecture['_id']}.pdf"
        self.assertTrue(lecture_pdf.is_file())
        from pypdf import PdfReader

        lecture_text = "\n".join(
            page.extract_text() or "" for page in PdfReader(lecture_pdf).pages
        )
        self.assertIn("Course Description", lecture_text)
        self.assertIn("Lecture Summary", lecture_text)
        self.assertIn("Learning Outcomes", lecture_text)
        self.assertIn("Bloom Level and Alignment", lecture_text)
        self.assertIn("Topic and Subtopic Bloom Assessment", lecture_text)
        self.assertIn("Control Flow and Decision Making", lecture_text)

        response = self.post(
            f"/lectures/{lecture['_id']}/move",
            {"course_id": course_id},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        course_page = self.client.get(f"/courses/{course_id}")
        self.assertIn(b"Search lecture titles", course_page.data)
        self.assertIn(b"Control Flow and Decision Making", course_page.data)
        self.assertEqual(
            self.app.extensions["local_store"].get_node(lecture["_id"])["parent_id"],
            course_id,
        )

        self.post(
            "/switch-role",
            {"user_id": "demo-admin"},
            follow_redirects=True,
        )
        response = self.post(
            f"/schools/{school_id}/aggregate",
            {},
            follow_redirects=True,
        )
        self.assertEqual(
            response.status_code,
            200,
            f"{response.request.path}: {response.get_data(as_text=True)}",
        )
        unaggregated_school_summary = json.loads(
            (Path(self.temp_dir.name) / "reports" / f"{school_id}.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertIn(
            "Explain the flow of a program",
            unaggregated_school_summary["school_learning_outcomes"],
        )
        self.assertEqual(
            unaggregated_school_summary["courses_overview"][0]["bloom_level"],
            "Understand",
        )

        self.post(
            "/switch-role",
            {"user_id": "demo-lecturer"},
            follow_redirects=True,
        )
        response = self.post(
            f"/courses/{course_id}/aggregate",
            {},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        course = self.app.extensions["local_store"].get_node(course_id)
        self.assertEqual(course["parsed_data"]["learning_outcomes"], ["Explain the flow of a program"])
        self.assertTrue((Path(self.temp_dir.name) / "reports" / f"{course_id}.pdf").is_file())
        course_pdf_text = "\n".join(
            page.extract_text() or ""
            for page in PdfReader(
                Path(self.temp_dir.name) / "reports" / f"{course_id}.pdf"
            ).pages
        )
        self.assertIn("Lecture Bloom Levels and Alignment", course_pdf_text)
        course_summary = json.loads(
            (Path(self.temp_dir.name) / "reports" / f"{course_id}.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(course_summary["total_lectures_aggregated"], 1)
        self.assertEqual(course_summary["course_topics"][0]["covered_in_lectures"], [1])
        self.assertEqual(
            set(course_summary),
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
        self.assertEqual(
            course_summary["lectures_included"][0]["lecture_title"],
            "Control Flow and Decision Making",
        )

        self.post(
            "/switch-role",
            {"user_id": "demo-admin"},
            follow_redirects=True,
        )
        response = self.post(
            f"/schools/{school_id}/aggregate",
            {},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        school_summary = json.loads(
            (Path(self.temp_dir.name) / "reports" / f"{school_id}.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(school_summary["courses_overview"][0]["course_code"], "CS101")
        self.assertEqual(school_summary["school_bloom_distribution"]["Understand"], 1)
        self.assertIn(
            "Design reliable software", school_summary["school_learning_outcomes"]
        )
        self.assertEqual(
            set(school_summary),
            {
                "university_name",
                "school_name",
                "date_created",
                "school_learning_outcomes",
                "courses_overview",
                "school_bloom_distribution",
            },
        )

    def test_course_access_is_limited_to_assigned_demo_lecturer(self) -> None:
        _, course_id = self.create_school_and_course()
        self.post("/switch-role", {"user_id": "demo-lecturer-2"})
        response = self.client.get(f"/courses/{course_id}")
        self.assertEqual(response.status_code, 403)

    def test_generated_learning_outcome_must_be_selected_before_saving(self) -> None:
        with patch("app.generate_lecture_json", return_value=_OUTLINE):
            response = self.client.post(
                "/lectures/upload",
                data={
                    "csrf_token": self.csrf(),
                    "course_id": "",
                    "file": (BytesIO(b"Lecture content"), "lecture.txt"),
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 302)
        draft_id = response.location.split("/")[-2]
        outcomes_url = f"/lectures/drafts/{draft_id}/outcomes"
        self.assertEqual(
            self.app.extensions["local_store"].list_nodes("LECTURE"), []
        )
        response = self.client.get(outcomes_url)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'name="generated_outcomes" value="0"', response.data)

        response = self.post(
            outcomes_url,
            {"generated_outcomes": "0"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        lecture = self.app.extensions["local_store"].list_nodes("LECTURE")[0]
        self.assertEqual(
            lecture["parsed_data"]["learning_outcomes"],
            ["Explain a program's control flow"],
        )
        self.assertEqual(lecture["metadata"]["outcome_mode"], "generated")
        self.assertEqual(
            lecture["parsed_data"]["lecture_outline"]["provenance"][-1]["status"],
            "inferred",
        )

    def test_generated_outcome_can_be_saved_without_provenance(self) -> None:
        outline_without_provenance = {
            key: value
            for key, value in _OUTLINE.items()
            if key != "lecture_title"
        }
        outline_without_provenance["provenance"] = None
        with patch(
            "app.generate_lecture_json",
            return_value=outline_without_provenance,
        ):
            response = self.client.post(
                "/lectures/upload",
                data={
                    "csrf_token": self.csrf(),
                    "course_id": "",
                    "file": (BytesIO(b"Lecture content"), "lecture.txt"),
                },
                content_type="multipart/form-data",
            )

        draft_id = response.location.split("/")[-2]
        outcomes_url = f"/lectures/drafts/{draft_id}/outcomes"
        response = self.post(
            outcomes_url,
            {"generated_outcomes": "0"},
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        lecture = self.app.extensions["local_store"].list_nodes("LECTURE")[0]
        outcome_provenance = lecture["parsed_data"]["lecture_outline"]["provenance"]
        self.assertEqual(
            outcome_provenance,
            [],
        )
        self.assertEqual(
            lecture["parsed_data"]["lecture_title"],
            "Control flow",
        )

    def test_alignment_assesses_topic_and_subtopic_action_verbs(self) -> None:
        result = _alignment(
            [
                {
                    "topic": "Compare sorting algorithms",
                    "subtopics": ["Analyzing time complexity", "Identify stable sorts"],
                }
            ],
            "Analyze",
        )

        self.assertEqual(
            [item["inferred_level"] for item in result["items"]],
            ["Analyze", "Analyze", "Remember"],
        )
        self.assertEqual(
            [item["alignment"] for item in result["items"]],
            ["aligned", "aligned", "below_target"],
        )
        self.assertEqual(result["alignment_percent"], 67)
        self.assertFalse(result["is_aligned"])

    def test_outcome_selection_is_required_and_draft_is_preserved(self) -> None:
        with patch("app.generate_lecture_json", return_value=_OUTLINE):
            response = self.client.post(
                "/lectures/upload",
                data={
                    "csrf_token": self.csrf(),
                    "course_id": "",
                    "file": (BytesIO(b"Lecture content"), "lecture.txt"),
                },
                content_type="multipart/form-data",
            )
        draft_id = response.location.split("/")[-2]
        outcomes_url = f"/lectures/drafts/{draft_id}/outcomes"

        response = self.post(outcomes_url, {}, follow_redirects=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Select at least one suggested outcome", response.data)
        self.assertIsNotNone(
            self.app.extensions["local_store"].get_draft(draft_id)
        )
        self.assertEqual(
            self.app.extensions["local_store"].list_nodes("LECTURE"), []
        )

    def test_generated_and_manual_outcome_modes_are_exclusive(self) -> None:
        with patch("app.generate_lecture_json", return_value=_OUTLINE):
            response = self.client.post(
                "/lectures/upload",
                data={
                    "csrf_token": self.csrf(),
                    "course_id": "",
                    "file": (BytesIO(b"Lecture content"), "lecture.txt"),
                },
                content_type="multipart/form-data",
            )
        draft_id = response.location.split("/")[-2]
        response = self.post(
            f"/lectures/drafts/{draft_id}/outcomes",
            {
                "generated_outcomes": "0",
                "manual_outcomes": "Explain the flow of a program",
            },
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            b"Choose generated suggestions or enter your own outcomes",
            response.data,
        )
        self.assertEqual(
            self.app.extensions["local_store"].list_nodes("LECTURE"), []
        )

    def test_discarding_lecture_draft_removes_temporary_data(self) -> None:
        with patch("app.generate_lecture_json", return_value=_OUTLINE):
            response = self.client.post(
                "/lectures/upload",
                data={
                    "csrf_token": self.csrf(),
                    "course_id": "",
                    "file": (BytesIO(b"Lecture content"), "lecture.txt"),
                },
                content_type="multipart/form-data",
            )
        draft_id = response.location.split("/")[-2]
        draft = self.app.extensions["local_store"].get_draft(draft_id)
        upload_path = (
            self.app.extensions["local_store"].uploads_dir
            / draft["upload_filename"]
        )

        response = self.post(
            f"/lectures/drafts/{draft_id}/cancel",
            {},
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(
            self.app.extensions["local_store"].get_draft(draft_id)
        )
        self.assertFalse(upload_path.exists())

    def test_lecture_draft_is_only_available_to_its_creator(self) -> None:
        with patch("app.generate_lecture_json", return_value=_OUTLINE):
            response = self.client.post(
                "/lectures/upload",
                data={
                    "csrf_token": self.csrf(),
                    "course_id": "",
                    "file": (BytesIO(b"Lecture content"), "lecture.txt"),
                },
                content_type="multipart/form-data",
            )
        draft_id = response.location.split("/")[-2]
        self.post("/switch-role", {"user_id": "demo-lecturer-2"})

        response = self.client.get(f"/lectures/drafts/{draft_id}/outcomes")

        self.assertEqual(response.status_code, 403)

    def test_missing_csrf_token_is_rejected(self) -> None:
        response = self.client.post(
            "/switch-role",
            data={"user_id": "demo-admin"},
        )
        self.assertEqual(response.status_code, 400)

    def test_text_files_are_extracted_as_paragraphs(self) -> None:
        text_path = Path(self.temp_dir.name) / "source.txt"
        text_path.write_text("First idea\n\nSecond idea\n", encoding="utf-8")
        extracted = extract_document(text_path)
        self.assertEqual(extracted["format"], "txt")
        self.assertEqual(
            [item["text"] for item in extracted["content"]],
            ["First idea", "Second idea"],
        )

    def test_remote_provider_rejects_upload_without_consent(self) -> None:
        with patch.dict(os.environ, {"LECTURE_LLM_PROVIDER": "openrouter"}):
            response = self.client.post(
                "/lectures/upload",
                data={
                    "csrf_token": self.csrf(),
                    "course_id": "",
                    "outcome_mode": "generated",
                    "file": (BytesIO(b"Lecture content"), "lecture.txt"),
                },
                content_type="multipart/form-data",
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"pass --allow-remote", response.data)
        self.assertEqual(
            self.app.extensions["local_store"].list_nodes("LECTURE"), []
        )


if __name__ == "__main__":
    unittest.main()

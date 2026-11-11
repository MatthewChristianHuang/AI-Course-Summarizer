from __future__ import annotations

import json
from io import BytesIO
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

    def test_admin_dashboard_discloses_active_persistent_data_directory(self) -> None:
        self.post("/switch-role", {"user_id": "demo-admin"})

        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            str(Path(self.temp_dir.name).resolve()).encode(),
            response.data,
        )
        self.assertIn(b"store.json", response.data)

    def test_admin_deleting_course_cascades_lectures_and_local_files(self) -> None:
        school_id, course_id = self.create_school_and_course()
        store = self.app.extensions["local_store"]
        lecture_id = LocalStore.new_id()
        upload_name = f"{lecture_id}.txt"
        upload_path = store.uploads_dir / upload_name
        report_path = store.reports_dir / f"{lecture_id}.pdf"
        course_report = store.reports_dir / f"{course_id}.pdf"
        school_report = store.reports_dir / f"{school_id}.pdf"
        upload_path.write_text("source", encoding="utf-8")
        report_path.write_text("report", encoding="utf-8")
        course_report.write_text("course report", encoding="utf-8")
        school_report.write_text("school report", encoding="utf-8")
        school = store.get_node(school_id)
        store.update_node(
            school_id,
            {
                "generated_pdf_url": f"reports/{school_id}.pdf",
                "parsed_data": {
                    **school["parsed_data"],
                    "school_summary": {"courses_overview": []},
                    "summary": "Old school report",
                },
            },
        )
        lecture = {
            "_id": lecture_id,
            "type": "LECTURE",
            "name": "Lecture 1: Test",
            "parent_id": course_id,
            "created_by": "demo-lecturer",
            "metadata": {
                "original_file_url": f"uploads/{upload_name}",
                "sequence_number": 1,
            },
            "parsed_data": {},
        }
        store.add_node(lecture)
        draft_id = LocalStore.new_id()
        draft_upload = store.uploads_dir / f"{draft_id}.txt"
        draft_upload.write_text("draft source", encoding="utf-8")
        store.add_draft(
            draft_id,
            {
                "course_id": course_id,
                "upload_filename": draft_upload.name,
                "created_by": "demo-lecturer",
            },
        )
        self.post("/switch-role", {"user_id": "demo-admin"})

        response = self.post(
            f"/courses/{course_id}/delete",
            {},
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(store.get_node(course_id))
        self.assertIsNone(store.get_node(lecture_id))
        self.assertFalse(upload_path.exists())
        self.assertFalse(report_path.exists())
        self.assertFalse(course_report.exists())
        self.assertFalse(draft_upload.exists())
        self.assertIsNone(store.get_draft(draft_id))
        self.assertFalse(school_report.exists())
        updated_school = store.get_node(school_id)
        self.assertIsNone(updated_school["generated_pdf_url"])
        self.assertNotIn("school_summary", updated_school["parsed_data"])

    def test_admin_deleting_school_cascades_courses_and_lectures(self) -> None:
        school_id, course_id = self.create_school_and_course()
        store = self.app.extensions["local_store"]
        lecture_id = LocalStore.new_id()
        store.add_node(
            {
                "_id": lecture_id,
                "type": "LECTURE",
                "name": "Lecture 1: Test",
                "parent_id": course_id,
                "created_by": "demo-lecturer",
                "metadata": {},
                "parsed_data": {},
            }
        )
        self.post("/switch-role", {"user_id": "demo-admin"})

        response = self.post(
            f"/schools/{school_id}/delete",
            {},
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(store.get_node(school_id))
        self.assertIsNone(store.get_node(course_id))
        self.assertIsNone(store.get_node(lecture_id))

    def test_lecturer_can_delete_owned_lecture_but_not_another_users(self) -> None:
        store = self.app.extensions["local_store"]
        owned_id = LocalStore.new_id()
        other_id = LocalStore.new_id()
        for lecture_id, owner in (
            (owned_id, "demo-lecturer"),
            (other_id, "demo-lecturer-2"),
        ):
            store.add_node(
                {
                    "_id": lecture_id,
                    "type": "LECTURE",
                    "name": f"Lecture {lecture_id}",
                    "parent_id": None,
                    "created_by": owner,
                    "metadata": {},
                    "parsed_data": {},
                    "created_at": "2026-10-25T00:00:00+00:00",
                }
            )

        response = self.post(
            f"/lectures/{owned_id}/delete",
            {},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(store.get_node(owned_id))
        self.assertIsNotNone(store.get_node(other_id))
        self.assertEqual(
            self.client.post(
                f"/lectures/{other_id}/delete",
                data={"csrf_token": self.csrf()},
            ).status_code,
            403,
        )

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

    def test_multiple_uploads_are_reviewed_and_saved_in_sequence(self) -> None:
        second_outline = {
            **_OUTLINE,
            "lecture_title": "Loops and Iteration",
            "lecture_no": 2,
        }
        with patch(
            "app.generate_lecture_json",
            side_effect=[_OUTLINE, second_outline],
        ) as generate:
            response = self.client.post(
                "/lectures/upload",
                data={
                    "csrf_token": self.csrf(),
                    "course_id": "",
                    "course_description": "",
                    "files": [
                        (BytesIO(b"lecture one"), "lecture-1.txt"),
                        (BytesIO(b"lecture two"), "lecture-2.txt"),
                    ],
                },
                content_type="multipart/form-data",
            )

        self.assertEqual(generate.call_count, 2)
        self.assertEqual(response.status_code, 302)
        first_draft_id = response.location.split("/")[-2]
        drafts = self.app.extensions["local_store"].list_drafts()
        self.assertEqual(len(drafts), 2)
        first_draft = self.app.extensions["local_store"].get_draft(first_draft_id)
        self.assertEqual(first_draft["batch_index"], 1)
        self.assertEqual(first_draft["batch_count"], 2)
        self.assertEqual(first_draft["source_filename"], "lecture-1.txt")

        first_review = self.client.get(response.location)
        self.assertEqual(first_review.status_code, 200)
        self.assertIn(b"lecture 1 of 2", first_review.data)
        response = self.post(
            response.location,
            {},
        )

        self.assertEqual(response.status_code, 302)
        second_draft_id = response.location.split("/")[-2]
        self.assertNotEqual(first_draft_id, second_draft_id)
        second_draft = self.app.extensions["local_store"].get_draft(second_draft_id)
        self.assertEqual(second_draft["batch_index"], 2)
        self.assertEqual(second_draft["source_filename"], "lecture-2.txt")

        response = self.post(
            response.location,
            {},
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn("/lectures/", response.location)
        lectures = self.app.extensions["local_store"].list_nodes("LECTURE")
        self.assertEqual(len(lectures), 2)
        self.assertEqual(
            {lecture["metadata"]["source_filename"] for lecture in lectures},
            {"lecture-1.txt", "lecture-2.txt"},
        )
        self.assertEqual(self.app.extensions["local_store"].list_drafts(), [])

    def test_cancelling_multi_upload_discards_remaining_drafts_and_files(self) -> None:
        second_outline = {**_OUTLINE, "lecture_title": "Loops"}
        with patch(
            "app.generate_lecture_json",
            side_effect=[_OUTLINE, second_outline],
        ):
            response = self.client.post(
                "/lectures/upload",
                data={
                    "csrf_token": self.csrf(),
                    "course_id": "",
                    "files": [
                        (BytesIO(b"lecture one"), "lecture-1.txt"),
                        (BytesIO(b"lecture two"), "lecture-2.txt"),
                    ],
                },
                content_type="multipart/form-data",
            )

        draft_id = response.location.split("/")[-2]
        drafts = self.app.extensions["local_store"].list_drafts()
        upload_paths = [
            self.app.extensions["local_store"].uploads_dir
            / draft["upload_filename"]
            for _, draft in drafts
        ]

        response = self.post(
            f"/lectures/drafts/{draft_id}/cancel",
            {},
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.app.extensions["local_store"].list_drafts(), [])
        self.assertTrue(all(not path.exists() for path in upload_paths))
        self.assertEqual(self.app.extensions["local_store"].list_nodes("LECTURE"), [])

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
        self.assertIn(b"Generated", outcomes_page.data)
        self.assertNotIn(b'name="generated_outcomes"', outcomes_page.data)
        self.assertNotIn(b'name="manual_outcomes"', outcomes_page.data)
        response = self.post(outcomes_url, {}, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        lecture = self.app.extensions["local_store"].list_nodes("LECTURE")[0]
        self.assertIsNone(lecture["parent_id"])
        self.assertEqual(
            lecture["parsed_data"]["learning_outcomes"],
            ["Explain a program's control flow"],
        )
        self.assertEqual(
            lecture["parsed_data"]["learning_outcome_origins"],
            ["Generated"],
        )
        self.assertEqual(
            lecture["parsed_data"]["lecture_title"],
            "Control Flow and Decision Making",
        )
        self.assertEqual(
            lecture["parsed_data"]["bloom_alignment"]["alignment_percent"],
            None,
        )
        self.assertNotIn("topic_alignment", lecture["parsed_data"]["topics"][0])
        self.assertNotIn("bloom_level", lecture["parsed_data"]["topics"][0])
        self.assertIn("items", lecture["parsed_data"]["bloom_alignment"])
        self.assertEqual(
            lecture["parsed_data"]["lecture_outline"]["bloom_level"][
                "bloom_description"
            ],
            "Explain ideas or concepts in one's own words.",
        )
        self.assertEqual(
            lecture["parsed_data"]["lecture_outline"]["provenance"][-1]["status"],
            "inferred",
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
        self.assertIn("Generated:", lecture_text)
        self.assertIn("Bloom Level and Alignment", lecture_text)
        self.assertIn("Topic and Subtopic Bloom Assessment", lecture_text)
        self.assertIn("Control Flow and Decision Making", lecture_text)
        self.assertNotIn("detected level", lecture_text.lower())
        lecture_page = self.client.get(f"/lectures/{lecture['_id']}")
        self.assertIn(b"Topic and subtopic alignment", lecture_page.data)
        self.assertNotIn(b"Detected action level", lecture_page.data)

        response = self.post(
            f"/lectures/{lecture['_id']}/move",
            {"course_id": course_id},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        course_page = self.client.get(f"/courses/{course_id}")
        self.assertIn(b"Search lecture titles", course_page.data)
        self.assertIn(b"Control Flow and Decision Making", course_page.data)
        self.assertNotIn(b"Bloom", course_page.data)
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
            "Explain a program's control flow",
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
        self.assertEqual(
            course["parsed_data"]["learning_outcomes"],
            ["Explain a program's control flow"],
        )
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

    def test_generated_learning_outcome_is_saved_without_selection(self) -> None:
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
        self.assertIn(b"Source-stated or generated", response.data)
        self.assertNotIn(b'name="generated_outcomes"', response.data)
        self.assertNotIn(b'name="manual_outcomes"', response.data)

        response = self.post(
            outcomes_url,
            {},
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
            lecture["parsed_data"]["learning_outcome_origins"],
            ["Generated"],
        )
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
            {},
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        lecture = self.app.extensions["local_store"].list_nodes("LECTURE")[0]
        outcome_provenance = lecture["parsed_data"]["lecture_outline"]["provenance"]
        self.assertEqual(
            outcome_provenance,
            None,
        )
        self.assertEqual(
            lecture["parsed_data"]["lecture_title"],
            "Control flow",
        )
        self.assertEqual(
            lecture["parsed_data"]["learning_outcome_origins"],
            ["Generated"],
        )

    def test_alignment_assesses_learning_outcomes_only(self) -> None:
        result = _alignment(
            [
                {
                    "topic": "Compare sorting algorithms",
                    "subtopics": ["Analyzing time complexity", "Identify stable sorts"],
                }
            ],
            "Analyze",
            learning_outcomes=[
                "Compare sorting algorithms",
                "Identify stable sorts",
            ],
        )

        self.assertEqual(
            [item["inferred_level"] for item in result["items"]],
            ["Analyze", "Remember"],
        )
        self.assertEqual(
            [item["alignment"] for item in result["items"]],
            ["aligned", "below_target"],
        )
        self.assertEqual(result["alignment_percent"], 50)
        self.assertFalse(result["is_aligned"])

    def test_source_stated_outcomes_are_labeled_without_selection(self) -> None:
        source_outline = {
            **_OUTLINE,
            "provenance": [
                {
                    "field": "learning_outcomes[0]",
                    "status": "explicit",
                    "evidence": [
                        {"source": "page:1", "quote": "Explain a program's control flow"}
                    ],
                }
            ],
        }
        with patch("app.generate_lecture_json", return_value=source_outline):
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
        outcomes_page = self.client.get(outcomes_url)
        self.assertIn(b"Source-stated", outcomes_page.data)
        response = self.post(outcomes_url, {}, follow_redirects=True)

        self.assertEqual(response.status_code, 200)
        lecture = self.app.extensions["local_store"].list_nodes("LECTURE")[0]
        self.assertEqual(
            lecture["parsed_data"]["learning_outcome_origins"],
            ["Source-stated"],
        )
        self.assertEqual(lecture["metadata"]["outcome_mode"], "source-stated")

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

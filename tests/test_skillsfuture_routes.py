import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import _node, create_app


class SkillsFutureRouteTests(unittest.TestCase):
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
        self.course = self._add_course("Course One", "CS101")
        self.other_course = self._add_course("Course Two", "CS102")
        self.client = self.app.test_client()
        self.client.get("/")
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "demo-lecturer"
            self.csrf_token = browser_session["csrf_token"]

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def _add_course(self, name: str, code: str) -> dict[str, object]:
        return self.store.add_node(
            _node(
                "COURSE",
                name,
                code,
                self.school["_id"],
                "demo-admin",
                ["demo-lecturer"],
                {"description": "Test course"},
                {
                    "summary": None,
                    "learning_outcomes": ["Design data models using SQL."],
                    "topics": [],
                },
            )
        )

    def test_user_can_confirm_add_remove_and_share_job_roles(self) -> None:
        suggested_role = {
            "role_id": "skillsfuture-data-analyst",
            "job_role": "Data Analyst",
            "sector": "Infocomm Technology",
            "track": "Data",
            "source": "skillsfuture",
            "match_score": 0.8,
            "matched_outcomes": ["Design data models using SQL."],
            "matched_items": [
                {
                    "knowledge_ability_item": "Design relational data models using SQL",
                    "tsc_code": "ICT-DATA-01",
                    "tsc_title": "Database Design",
                    "classification": "Ability",
                    "matched_outcome": "Design data models using SQL.",
                    "match_score": 0.8,
                    "match_reason": "The skill directly involves relational data modelling.",
                }
            ],
        }
        rejected_role = {
            **suggested_role,
            "role_id": "skillsfuture-database-administrator",
            "job_role": "Database Administrator",
        }
        additional_role = {
            "role_id": "skillsfuture-product-analyst",
            "job_role": "Product Analyst",
            "sector": "Infocomm Technology",
            "track": "Product Management",
        }

        with patch(
            "app.recommend_job_roles",
            return_value=[suggested_role, rejected_role],
        ), patch("app.job_role_options", return_value=[additional_role]):
            response = self.client.post(
                f"/courses/{self.course['_id']}/potential-jobs/suggest",
                data={
                    "csrf_token": self.csrf_token,
                    "use_ai_skillsfuture": "on",
                },
            )
        self.assertEqual(response.status_code, 302)
        review_url = response.headers["Location"]
        review = self.client.get(review_url)
        self.assertEqual(review.status_code, 200)
        self.assertIn(b"Design relational data models using SQL", review.data)
        self.assertIn(b"Product Analyst", review.data)

        response = self.client.post(
            review_url,
            data={
                "csrf_token": self.csrf_token,
                "selected_job_roles": [suggested_role["role_id"]],
                "additional_job_role_ids": [additional_role["role_id"]],
                "action": "confirm",
            },
        )
        self.assertEqual(response.status_code, 302)
        saved = self.store.get_node(self.course["_id"])
        self.assertEqual(
            {role["role_id"] for role in saved["parsed_data"]["potential_job_roles"]},
            {suggested_role["role_id"], additional_role["role_id"]},
        )
        course_page = self.client.get(f"/courses/{self.course['_id']}")
        self.assertEqual(course_page.status_code, 200)
        self.assertIn(b"Data Analyst", course_page.data)
        self.assertIn(b"Product Analyst", course_page.data)

        with patch(
            "app.recommend_job_roles", return_value=[suggested_role]
        ), patch("app.job_role_options", return_value=[additional_role]):
            response = self.client.post(
                f"/courses/{self.other_course['_id']}/potential-jobs/suggest",
                data={
                    "csrf_token": self.csrf_token,
                    "use_ai_skillsfuture": "on",
                },
            )
        second_review_url = response.headers["Location"]
        response = self.client.post(
            second_review_url,
            data={
                "csrf_token": self.csrf_token,
                "selected_job_roles": [suggested_role["role_id"]],
                "action": "confirm",
            },
        )
        self.assertEqual(response.status_code, 302)

        role_page = self.client.get(f"/jobs/{suggested_role['role_id']}")
        self.assertEqual(role_page.status_code, 200)
        self.assertIn(b"CS101", role_page.data)
        self.assertIn(b"CS102", role_page.data)
        self.assertNotIn(b"Database Administrator", role_page.data)

    def test_suggestions_require_course_access(self) -> None:
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "demo-lecturer-2"

        response = self.client.post(
            f"/courses/{self.course['_id']}/potential-jobs/suggest",
            data={
                "csrf_token": self.csrf_token,
                "use_ai_skillsfuture": "on",
            },
        )
        self.assertEqual(response.status_code, 403)

    def test_suggestions_require_explicit_ai_consent(self) -> None:
        with patch("app.recommend_job_roles") as recommend:
            response = self.client.post(
                f"/courses/{self.course['_id']}/potential-jobs/suggest",
                data={"csrf_token": self.csrf_token},
            )

        self.assertEqual(response.status_code, 302)
        recommend.assert_not_called()

    def test_only_roles_from_catalogue_can_be_added(self) -> None:
        draft_id = self.store.new_id()
        catalogue_role = {
            "role_id": "skillsfuture-data-analyst",
            "job_role": "Data Analyst",
            "sector": "Infocomm Technology",
            "track": "Data",
        }
        self.store.add_draft(
            draft_id,
            {
                "kind": "job_role_review",
                "created_by": "demo-lecturer",
                "course_id": self.course["_id"],
                "suggestions": [],
                "available_roles": [catalogue_role],
            },
        )

        response = self.client.post(
            f"/courses/job-role-drafts/{draft_id}",
            data={
                "csrf_token": self.csrf_token,
                "additional_job_role_ids": ["not-in-the-skillsfuture-catalogue"],
                "action": "confirm",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Select additional roles from the SkillsFuture list", response.data)
        saved = self.store.get_node(self.course["_id"])
        self.assertNotIn("potential_job_roles", saved["parsed_data"])


if __name__ == "__main__":
    unittest.main()

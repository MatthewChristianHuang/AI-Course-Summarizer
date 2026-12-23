import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from openpyxl import Workbook

from backend_tools.skillsfuture import (
    _dataset_needs_refresh,
    _download_dataset,
    _ensure_dataset,
    job_role_options,
    recommend_job_roles,
)


class SkillsFutureTests(unittest.TestCase):
    def test_outcome_matches_ka_item_and_crosswalks_to_job_roles(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            data_dir = Path(temporary_directory)
            dataset_dir = data_dir / "skillsfuture"
            dataset_dir.mkdir()
            workbook_path = dataset_dir / "skillsfuture-framework-dataset.xlsx"
            workbook = Workbook()
            ka_sheet = workbook.active
            ka_sheet.title = "TSC_CCS_K&A"
            ka_sheet.append(
                [
                    "TSC_CCS Type",
                    "TSC_CCS Code",
                    "Sector",
                    "TSC_CCS Category",
                    "TSC_CCS Title",
                    "TSC_CCS Description",
                    "Proficiency Level",
                    "Proficiency Description",
                    "Knowledge / Ability Items",
                    "Knowledge / Ability Classification",
                ]
            )
            ka_sheet.append(
                [
                    "tsc",
                    "ICT-DATA-01",
                    "Infocomm Technology",
                    "Data",
                    "Database Design",
                    "Design and manage business databases",
                    "4",
                    "Develop data models",
                    "Design relational data models using SQL",
                    "ability",
                ]
            )
            ka_sheet.append(
                [
                    "tsc",
                    "ICT-DATA-02",
                    "Infocomm Technology",
                    "Data",
                    "Data Quality",
                    "Review and improve data quality",
                    "4",
                    "Identify data quality issues",
                    "Validate data quality and resolve inconsistent records",
                    "ability",
                ]
            )
            role_sheet = workbook.create_sheet("Job Role_TSC_CCS")
            role_sheet.append(
                [
                    "Sector",
                    "Track",
                    "Job Role",
                    "TSC_CCS Title",
                    "TSC_CCS Type",
                    "Proficiency Level",
                    "TSC_CCS Code",
                ]
            )
            role_sheet.append(
                [
                    "Infocomm Technology",
                    "Data",
                    "Data Analyst",
                    "Database Design",
                    "tsc",
                    "4",
                    "ICT-DATA-01",
                ]
            )
            role_sheet.append(
                [
                    "Infocomm Technology",
                    "Data",
                    "Database Administrator",
                    "Database Design",
                    "tsc",
                    "4",
                    "ICT-DATA-01",
                ]
            )
            role_sheet.append(
                [
                    "Infocomm Technology",
                    "Data",
                    "Data Quality Analyst",
                    "Data Quality",
                    "tsc",
                    "4",
                    "ICT-DATA-02",
                ]
            )
            workbook.save(workbook_path)

            options = job_role_options(data_dir)
            self.assertEqual(
                {role["job_role"] for role in options},
                {"Data Analyst", "Database Administrator", "Data Quality Analyst"},
            )
            self.assertTrue(
                all(
                    {"role_id", "job_role", "sector", "track"} <= role.keys()
                    for role in options
                )
            )
            outcomes = ["Design relational data models using SQL."]

            def ai_response(messages, model, api_key, **kwargs):
                supplied = json.loads(messages[1]["content"])
                self.assertEqual(supplied[0]["learning_outcome"], outcomes[0])
                self.assertIn(
                    "Design relational data models using SQL",
                    supplied[0]["candidates"][0]["knowledge_ability_item"],
                )
                candidate_id = supplied[0]["candidates"][0]["candidate_id"]
                if ai_response.calls == 0:
                    relevance = 0.92
                    reason = "The item directly requires relational data modelling."
                elif ai_response.calls == 1:
                    relevance = 0.50
                    reason = "Only a broad conceptual similarity."
                else:
                    candidate_id = "not-a-supplied-candidate"
                    relevance = 0.99
                    reason = "This item was not in the supplied candidate list."
                ai_response.calls += 1
                return json.dumps(
                    {
                        "matches": [
                            {
                                "outcome_index": 0,
                                "candidates": [
                                    {
                                        "candidate_id": candidate_id,
                                        "relevance": relevance,
                                        "reason": reason,
                                    }
                                ],
                            }
                        ]
                    }
                )

            ai_response.calls = 0
            with patch(
                "backend_tools.skillsfuture.configured_api_key",
                return_value="test-key",
            ), patch(
                "backend_tools.skillsfuture.chat_completion_content",
                side_effect=ai_response,
            ) as completion:
                suggestions = recommend_job_roles(outcomes, data_dir)
                weak_suggestions = recommend_job_roles(outcomes, data_dir)
                with self.assertRaisesRegex(RuntimeError, "candidate"):
                    recommend_job_roles(outcomes, data_dir)

        self.assertEqual(
            {suggestion["job_role"] for suggestion in suggestions},
            {"Data Analyst", "Database Administrator"},
        )
        self.assertTrue(
            all(
                suggestion["matched_outcomes"]
                == ["Design relational data models using SQL."]
                for suggestion in suggestions
            )
        )
        self.assertTrue(
            all(
                suggestion["matched_items"][0]["tsc_code"] == "ICT-DATA-01"
                for suggestion in suggestions
            )
        )
        self.assertEqual(weak_suggestions, [])
        self.assertEqual(completion.call_count, 3)

    def test_dataset_is_refreshed_at_the_configured_age(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            workbook_path = Path(temporary_directory) / "dataset.xlsx"
            workbook_path.write_bytes(b"cached workbook")
            modified_at = workbook_path.stat().st_mtime
            with patch.dict(
                os.environ,
                {"SKILLSFUTURE_DATASET_REFRESH_HOURS": "1"},
            ):
                self.assertFalse(
                    _dataset_needs_refresh(workbook_path, modified_at + 3599)
                )
                with patch(
                    "backend_tools.skillsfuture._download_dataset"
                ) as download:
                    _ensure_dataset(workbook_path, modified_at + 3600)
                download.assert_called_once_with(workbook_path)

    def test_invalid_refresh_does_not_replace_the_cached_workbook(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            workbook_path = Path(temporary_directory) / "dataset.xlsx"
            workbook_path.write_bytes(b"existing workbook")
            response = MagicMock()
            response.__enter__.return_value.read.return_value = b"not an xlsx file"
            with patch.dict(
                    os.environ,
                    {"SKILLSFUTURE_DATASET_URL": "https://example.test/dataset.xlsx"},
            ), patch(
                    "backend_tools.skillsfuture.urlopen",
                    return_value=response,
            ):
                    with self.assertRaisesRegex(RuntimeError, "valid XLSX"):
                        _download_dataset(workbook_path)

            self.assertEqual(workbook_path.read_bytes(), b"existing workbook")


if __name__ == "__main__":
    unittest.main()

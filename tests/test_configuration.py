import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend_tools.local_store import LocalStore
from backend_tools.llm_config import (
    api_key,
    chat_completions_url,
    model_name,
    reasoning_options,
)
from backend_tools.storage import create_store, new_id


class ConfigurationTests(unittest.TestCase):
    def test_llm_settings_use_central_overrides_and_legacy_names(self) -> None:
        with patch.dict(
            os.environ,
            {
                "LLM_API_URL": "https://llm.example/v1/chat/completions",
                "LLM_URL": "https://legacy.example/v1/chat/completions",
                "LLM_API_KEY": "central-key",
                "OPENROUTER_API_KEY": "legacy-key",
                "LLM_MODEL": "central-model",
                "OPENROUTER_MODEL": "legacy-model",
            },
            clear=True,
        ):
            self.assertEqual(
                chat_completions_url(),
                "https://llm.example/v1/chat/completions",
            )
            self.assertEqual(api_key(), "central-key")
            self.assertEqual(model_name(), "central-model")

        with patch.dict(
            os.environ,
            {
                "LLM_URL": "https://legacy.example/v1/chat/completions",
                "OPENROUTER_API_KEY": "legacy-key",
                "OPENROUTER_MODEL": "legacy-model",
            },
            clear=True,
        ):
            self.assertEqual(
                chat_completions_url(),
                "https://legacy.example/v1/chat/completions",
            )
            self.assertEqual(api_key(), "legacy-key")
            self.assertEqual(model_name(), "legacy-model")

    def test_storage_provider_is_selected_in_one_factory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = create_store(Path(temporary_directory))

            self.assertIsInstance(store, LocalStore)
            self.assertTrue(store.uploads_dir.is_dir())
            self.assertTrue(store.reports_dir.is_dir())
            self.assertTrue(store.drafts_dir.is_dir())
            self.assertEqual(len(new_id()), 32)
            self.assertEqual(len(LocalStore.new_id()), 32)

    def test_reasoning_budget_can_be_configured_or_disabled(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(reasoning_options(), {"max_tokens": 1024})

        with patch.dict(
            os.environ,
            {"LLM_REASONING_MAX_TOKENS": "512"},
            clear=True,
        ):
            self.assertEqual(reasoning_options(), {"max_tokens": 512})

        with patch.dict(
            os.environ,
            {"LLM_REASONING_MAX_TOKENS": "0"},
            clear=True,
        ):
            self.assertEqual(reasoning_options(), {})

        with patch.dict(
            os.environ,
            {"LLM_REASONING_MAX_TOKENS": "-1"},
            clear=True,
        ):
            with self.assertRaisesRegex(ValueError, "non-negative integer"):
                reasoning_options()


if __name__ == "__main__":
    unittest.main()

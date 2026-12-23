import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from backend_tools.LectureJsonGenerator import (
    _completion_text,
    generate_lecture_json,
)


class LLMEmptyCompletionTests(unittest.TestCase):
    def test_extracts_text_from_openai_content_parts(self) -> None:
        content = [
            {"type": "text", "text": '{"learning_outcomes":'},
            {"type": "text", "text": '["Describe a concept."]}'},
        ]

        self.assertEqual(
            _completion_text(content),
            '{"learning_outcomes":["Describe a concept."]}',
        )
        self.assertIsNone(_completion_text(None))
        self.assertIsNone(_completion_text([{"type": "image"}]))

    def test_empty_provider_completion_saves_actionable_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            input_path = root / "lecture.json"
            input_path.write_text(
                json.dumps(
                    {
                        "content": [
                            {
                                "type": "page",
                                "number": 1,
                                "text": "A lecture introducing test concepts.",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            debug_path = root / "reports" / "lecture_generation_debug.json"
            provider_response = {
                "id": "test-response-id",
                "model": "test-provider/model",
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "reasoning": "Internal provider reasoning omitted.",
                        },
                    }
                ],
                "usage": {
                    "completion_tokens": 8192,
                    "completion_tokens_details": {"reasoning_tokens": 8192},
                },
            }

            with patch(
                "backend_tools.LectureJsonGenerator.urlopen",
                return_value=BytesIO(json.dumps(provider_response).encode()),
            ) as urlopen:
                with self.assertRaisesRegex(
                    RuntimeError,
                    r"finish_reason=length.*response_id=test-response-id",
                ):
                    generate_lecture_json(
                        input_path,
                        allow_remote=True,
                        openrouter_api_key="test-key",
                        debug_output_path=debug_path,
                    )

            request_payload = json.loads(urlopen.call_args.args[0].data)
            self.assertEqual(
                request_payload["reasoning"],
                {"max_tokens": 1024},
            )
            diagnostics = json.loads(debug_path.read_text(encoding="utf-8"))
            attempt = diagnostics["attempts"][0]
            self.assertEqual(
                attempt["response_metadata"]["response_model"],
                "test-provider/model",
            )
            self.assertTrue(attempt["response_metadata"]["has_reasoning"])
            self.assertEqual(attempt["response_metadata"]["completion_tokens"], 8192)
            self.assertEqual(attempt["response_metadata"]["reasoning_tokens"], 8192)
            self.assertNotIn(
                "Internal provider reasoning omitted.",
                debug_path.read_text(encoding="utf-8"),
            )


if __name__ == "__main__":
    unittest.main()

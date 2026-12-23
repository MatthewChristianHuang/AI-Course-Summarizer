import json
import unittest
from unittest.mock import patch

from backend_tools.llm_client import chat_completion_content


class _FakeResponse:
    def __init__(self, value: dict[str, object]) -> None:
        self.content = json.dumps(value).encode("utf-8")

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self) -> bytes:
        return self.content


class LLMClientTests(unittest.TestCase):
    def test_posts_json_and_extracts_text_completion_parts(self) -> None:
        response = _FakeResponse(
            {
                "choices": [
                    {
                        "message": {
                            "content": [
                                {"type": "text", "text": '{"matches":'},
                                {"type": "text", "text": "[] }"},
                            ]
                        }
                    }
                ]
            }
        )
        messages = [{"role": "user", "content": "Match these candidates."}]

        with patch(
            "backend_tools.llm_client.chat_completions_url",
            return_value="https://llm.example/chat/completions",
        ), patch(
            "backend_tools.llm_client.reasoning_options",
            return_value={"max_tokens": 1024},
        ), patch(
            "backend_tools.llm_client.urlopen",
            return_value=response,
        ) as open_url:
            content = chat_completion_content(
                messages,
                "test-model",
                "test-key",
                timeout=7,
                max_tokens=3000,
                include_reasoning_options=True,
            )

        self.assertEqual(content, '{"matches":[] }')
        request = open_url.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(request.full_url, "https://llm.example/chat/completions")
        self.assertEqual(open_url.call_args.kwargs["timeout"], 7)
        self.assertEqual(payload["model"], "test-model")
        self.assertEqual(payload["messages"], messages)
        self.assertEqual(payload["max_tokens"], 3000)
        self.assertEqual(payload["reasoning"], {"max_tokens": 1024})


if __name__ == "__main__":
    unittest.main()

import asyncio
import json
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import pytest

from gurtbot.features.chat.ai import INSTRUCTIONS, Haiku


def ask(respond: Callable[[httpx2.Request], httpx2.Response]) -> str | None:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    haiku = Haiku(anthropic.AsyncAnthropic(api_key="key", http_client=client, max_retries=0))
    return asyncio.run(haiku.ask("@Gurt hi"))


def make_response(text: str, stop_reason: str = "end_turn") -> httpx2.Response:
    body = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [
            {"type": "thinking", "thinking": "", "signature": "x"},
            {"type": "text", "text": text},
        ],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 10},
    }
    return httpx2.Response(200, json=body)


def test_only_the_message_and_the_instructions_are_sent() -> None:
    # Any: request bodies are nested JSON.
    requests: list[dict[str, Any]] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(json.loads(request.content))
        return make_response("hello\n")

    assert ask(respond) == "hello"
    (request,) = requests
    assert request["model"] == "claude-haiku-5-5"
    assert request["system"] == INSTRUCTIONS
    assert request["messages"] == [{"role": "user", "content": "@Gurt hi"}]


def test_own_name_is_left_out_of_the_reply() -> None:
    assert ask(lambda _: make_response("Gurt: 1789")) == "1789"


@pytest.mark.parametrize(
    ("text", "stop_reason"), [("i was abou", "max_tokens"), ("", "refusal"), ("", "end_turn")]
)
def test_unusable_reply_is_logged(
    text: str, stop_reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    assert ask(lambda _: make_response(text, stop_reason)) is None
    assert f"Haiku gave no usable reply: {stop_reason}" in caplog.text


def test_refused_request_is_logged_with_the_reason(caplog: pytest.LogCaptureFixture) -> None:
    error = {"type": "invalid_request_error", "message": "Your credit balance is too low"}
    response = httpx2.Response(400, json={"type": "error", "error": error})

    assert ask(lambda _: response) is None
    assert "Your credit balance is too low" in caplog.text


def test_lost_connection_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    def respond(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no internet", request=request)

    assert ask(respond) is None
    assert "Could not reach Anthropic" in caplog.text

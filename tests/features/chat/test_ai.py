import asyncio
import json
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import pytest

from gurtbot.features.chat.ai import PAUSE_SECONDS, Answer, Haiku, Note, Notes


# Any: request and response bodies are nested JSON.
def make_response(say: dict[str, Any] | str, stop_reason: str = "end_turn") -> httpx2.Response:
    text = say if isinstance(say, str) else json.dumps(say)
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
        "usage": {"input_tokens": 1000, "output_tokens": 100},
    }
    return httpx2.Response(200, json=body)


def make_error(status: int) -> httpx2.Response:
    error = {"type": "invalid_request_error", "message": "Your credit balance is too low"}
    return httpx2.Response(status, json={"type": "error", "error": error})


def make_haiku(
    respond: Callable[[httpx2.Request], httpx2.Response], now: Callable[[], float] = lambda: 0
) -> Haiku:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    return Haiku(anthropic.AsyncAnthropic(api_key="key", http_client=client, max_retries=0), now)


def test_answer_is_read_with_its_cost() -> None:
    requests: list[dict[str, Any]] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(json.loads(request.content))
        return make_response({"mood": "bit", "say": "no", "react": "none", "remember": "soup"})

    answer = asyncio.run(make_haiku(respond).ask("rules", "sam: hi"))

    # 1000 tokens at $0.10 and 100 at $0.50 per million.
    assert answer == Answer(cost=150_000, text="no", remember="soup")
    assert requests[0]["model"] == "claude-haiku-5-5"
    assert requests[0]["system"] == "rules"
    assert requests[0]["messages"] == [{"role": "user", "content": "sam: hi"}]
    assert not requests[0].keys() & {"temperature", "top_p", "top_k"}


def test_serious_answer_is_recognized() -> None:
    response = make_response({"mood": "real", "say": "", "react": "none", "remember": ""})

    answer = asyncio.run(make_haiku(lambda _: response).ask("", ""))

    assert answer and answer.is_real


@pytest.mark.parametrize(
    "response",
    [
        make_response("", "refusal"),
        make_response('{"mood": "bi', "max_tokens"),
        make_response("not json"),
        make_response("[]"),
    ],
)
def test_unusable_answer_says_nothing_but_still_costs(response: httpx2.Response) -> None:
    answer = asyncio.run(make_haiku(lambda _: response).ask("", ""))

    assert answer == Answer(cost=150_000)


def test_notes_are_read_with_their_cost() -> None:
    note = {"text": "sam hates soup", "about": ["sam"], "replaces": 4}
    good = make_response({"serious": False, "notes": [note]})
    bad = make_response("", "refusal")

    async def ask(response: httpx2.Response) -> Notes | None:
        return await make_haiku(lambda _: response).take_notes("", "")

    assert asyncio.run(ask(good)) == Notes(150_000, [Note("sam hates soup", ["sam"], 4)])
    assert asyncio.run(ask(bad)) == Notes(150_000)
    assert asyncio.run(ask(make_error(500))) is None


def test_rejected_request_pauses_chat_and_says_why(caplog: pytest.LogCaptureFixture) -> None:
    now = 0.0
    calls = 0

    def respond(_: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return make_error(400)

    async def ask_three_times() -> None:
        nonlocal now
        haiku = make_haiku(respond, lambda: now)
        assert await haiku.ask("", "") is None
        assert await haiku.ask("", "") is None
        now = PAUSE_SECONDS
        assert await haiku.ask("", "") is None

    asyncio.run(ask_three_times())

    assert calls == 2
    assert "Your credit balance is too low" in caplog.text


@pytest.mark.parametrize("status", [429, 500, 529])
def test_temporary_problems_do_not_pause_chat(status: int) -> None:
    good = make_response({"mood": "bit", "say": "hi", "react": "none", "remember": ""})
    responses = [make_error(status), good]

    async def ask_twice() -> list[Answer | None]:
        haiku = make_haiku(lambda _: responses.pop(0))
        return [await haiku.ask("", ""), await haiku.ask("", "")]

    first, second = asyncio.run(ask_twice())

    assert first is None
    assert second and second.text == "hi"


def test_lost_connection_gives_no_answer() -> None:
    def respond(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no internet", request=request)

    assert asyncio.run(make_haiku(respond).ask("", "")) is None

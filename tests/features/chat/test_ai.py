import asyncio
import json
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import pytest

from gurtbot.features.chat.ai import PAUSE_SECONDS, Answer, Haiku, Note, Notes


# Any: request and response bodies are nested JSON.
def make_response(
    say: dict[str, Any] | str = "", stop_reason: str = "end_turn", **tools: dict[str, Any]
) -> httpx2.Response:
    """Make a response with a text, if there is one, and uses of tools by their names."""
    content: list[dict[str, Any]] = [{"type": "thinking", "thinking": "", "signature": "x"}]
    if say:
        text = say if isinstance(say, str) else json.dumps(say)
        content.append({"type": "text", "text": text})
    for name, values in tools.items():
        content.append({"type": "tool_use", "id": f"use_{name}", "name": name, "input": values})
    body = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": content,
        "stop_reason": "tool_use" if tools else stop_reason,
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


def ask(*responses: httpx2.Response, can_stay_quiet: bool = False) -> tuple[Answer | None, Any]:
    """Return the answer and the bodies of the requests that were made for it."""
    requests: list[dict[str, Any]] = []
    left = list(responses)

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(json.loads(request.content))
        return left.pop(0)

    haiku = make_haiku(respond)
    answer = asyncio.run(haiku.ask("rules", "sam: hi", can_stay_quiet=can_stay_quiet))
    return answer, requests


def test_answer_is_plain_text_with_its_cost() -> None:
    answer, (request,) = ask(make_response("no"))

    # 1000 tokens at $0.10 and 100 at $0.50 per million.
    assert answer == Answer(cost=150_000, text="no")
    assert request["model"] == "claude-haiku-5-5"
    assert request["system"] == "rules"
    assert request["messages"] == [{"role": "user", "content": "sam: hi"}]
    assert request["output_config"] == {"effort": "low"}
    assert not request.keys() & {"temperature", "top_p", "top_k"}


def test_tools_can_come_with_text_or_without() -> None:
    react, remember = {"emoji": "🫠"}, {"note": "sam hates soup"}

    answer, requests = ask(make_response("fine", react=react, remember=remember))
    assert answer == Answer(150_000, "fine", "🫠", "sam hates soup")
    assert len(requests) == 1

    answer, requests = ask(make_response(react=react))
    assert answer == Answer(150_000, emoji="🫠")
    assert len(requests) == 1


@pytest.mark.parametrize("can_stay_quiet", [False, True])
def test_staying_quiet_is_only_offered_if_allowed(can_stay_quiet: bool) -> None:
    _, (request,) = ask(make_response("no"), can_stay_quiet=can_stay_quiet)

    names = [tool["name"] for tool in request["tools"]]
    assert names == ["react", "remember"] + ["stay_quiet"] * can_stay_quiet


def test_nothing_is_said_when_staying_quiet() -> None:
    answer, requests = ask(make_response("hm", stay_quiet={}), can_stay_quiet=True)

    assert answer == Answer(cost=150_000)
    assert len(requests) == 1


def test_gurt_still_says_something_after_only_remembering() -> None:
    noted = make_response(remember={"note": "sam hates soup"})

    answer, requests = ask(noted, make_response("fine"))

    assert answer == Answer(300_000, "fine", remember="sam hates soup")
    _, used, result = requests[1]["messages"]
    assert used["content"] == noted.json()["content"]
    assert result["content"] == [
        {"type": "tool_result", "tool_use_id": "use_remember", "content": "Done."}
    ]


def test_note_is_kept_if_the_second_request_fails() -> None:
    answer, _ = ask(make_response(remember={"note": "sam hates soup"}), make_error(500))

    assert answer == Answer(150_000, remember="sam hates soup")


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_unusable_answer_says_nothing_but_still_costs(stop_reason: str) -> None:
    answer, _ = ask(make_response("i was abou", stop_reason))

    assert answer == Answer(cost=150_000)


def test_notes_are_read_with_their_cost() -> None:
    note = {"text": "sam hates soup", "about": ["sam"], "replaces": 4}
    good = make_response({"serious": False, "notes": [note]})

    def take_notes(response: httpx2.Response) -> Notes | None:
        return asyncio.run(make_haiku(lambda _: response).take_notes("", ""))

    assert take_notes(good) == Notes(150_000, [Note("sam hates soup", ["sam"], 4)])
    for bad in (make_response("", "refusal"), make_response("not json"), make_response("[]")):
        assert take_notes(bad) == Notes(150_000)
    assert take_notes(make_error(500)) is None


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
    good = make_response("hi")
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

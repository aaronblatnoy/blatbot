"""A judgment about a long prompt must fit the judgment service's input limit.

The miss this covers: a prepared run's prompt carried a long thread and its context, about
100,000 characters. The complexity judgment sent all of it, the service answered HTTP 400
("max_tokens_exceeded"), and the log said only "400 Bad Request", so the cause stayed unknown.
"""
import asyncio

import httpx

from inkbox_claude.gate import taskpick
from inkbox_claude.gate.taskpick import JUDGE_PROMPT_CHARS, TaskPicker, fit_prompt, why_failed


def test_a_short_prompt_is_sent_whole():
    assert fit_prompt("book the room for Tuesday") == "book the room for Tuesday"
    assert fit_prompt(None) == ""
    assert fit_prompt("x" * JUDGE_PROMPT_CHARS) == "x" * JUDGE_PROMPT_CHARS


def test_a_long_prompt_keeps_its_start_and_its_end():
    text = "START " + "middle " * 30_000 + " END"
    fitted = fit_prompt(text)
    assert fitted.startswith("START ")
    assert fitted.endswith(" END")
    assert "characters left out" in fitted
    assert len(fitted) < JUDGE_PROMPT_CHARS + 80
    assert str(len(text) - JUDGE_PROMPT_CHARS) in fitted


class _Client:
    """Stands in for httpx.AsyncClient: records each body, answers like the service."""
    sent = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, json=None):
        _Client.sent.append(json)
        request = httpx.Request("POST", url)
        if len(json["state"]["task_prompt"]) > 80_000:
            return httpx.Response(400, json={"detail": {"error_type": "max_tokens_exceeded"}}, request=request)
        return httpx.Response(200, json={"answers": {"complex": {"noul": 0.8}}}, request=request)


def test_the_complexity_judgment_never_sends_a_whole_long_prompt(monkeypatch):
    _Client.sent = []
    monkeypatch.setattr(taskpick.httpx, "AsyncClient", _Client)
    prompt = "Read the thread below and say what is owed.\n" + "A line of the thread. " * 5_000
    assert len(prompt) > 100_000
    picker = TaskPicker(api_key="test-key")
    result = asyncio.run(picker.judge_complexity(prompt=prompt, summary="Thread", scopes=["web"]))
    assert result == {"complex": True, "p": 0.8, "reason": "ok"}
    sent = _Client.sent[0]["state"]["task_prompt"]
    assert len(sent) < JUDGE_PROMPT_CHARS + 80
    assert sent.startswith("Read the thread below and say what is owed.")


def test_every_judgment_that_takes_a_whole_prompt_fits_it():
    import inspect
    source = inspect.getsource(taskpick)
    assert '"task_prompt": prompt' not in source
    assert source.count('"task_prompt": fit_prompt(prompt)') >= 4


def test_a_failure_is_logged_with_the_services_own_reason(monkeypatch, caplog):
    class _Refuses(_Client):
        async def post(self, url, headers=None, json=None):
            request = httpx.Request("POST", url)
            return httpx.Response(400, json={"detail": {"error_type": "max_tokens_exceeded"}}, request=request)

    monkeypatch.setattr(taskpick.httpx, "AsyncClient", _Refuses)
    picker = TaskPicker(api_key="test-key")
    with caplog.at_level("WARNING", logger="inkbox_claude.gate.taskpick"):
        result = asyncio.run(picker.judge_complexity(prompt="short", summary="", scopes=[]))
    assert result["complex"] is None
    assert "HTTP 400" in caplog.text
    assert "max_tokens_exceeded" in caplog.text


def test_why_failed_without_a_response_says_the_error():
    assert why_failed(TimeoutError("timed out")) == "timed out"
    assert why_failed(ValueError()) == "ValueError"

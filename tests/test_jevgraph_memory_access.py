"""The graph engine (gate/jevgraph.py) reads long-term memory under the same rule as the
loop engine (JevAgent.run_loop): graphmem.groups_for_request. Before this, jevgraph.run
opened its ToolBox without memory_groups, the default (no memory) applied, and every
memory_search / memory_episodes call on the owner's own request answered "this request
may not read long-term memory", so a question about something he had said came back
as an error."""

import asyncio
from types import SimpleNamespace

from inkbox_claude.gate import graphmem, jevgraph
from inkbox_claude.gate import jevagent as ja


class _Stop(Exception):
    pass


def _run_and_capture(monkeypatch, scopes, chat="tg:42"):
    seen = {}

    class FakeBox:
        def __init__(self, *args, **kwargs):
            seen.update(kwargs)

        async def __aenter__(self):
            raise _Stop()   # the ToolBox's arguments are all this test needs

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(ja, "ToolBox", FakeBox)
    prompt = "what did I say about the plan"
    req = SimpleNamespace(id=1, prompt=prompt, prompt_sha256=ja.sha256(prompt), original_message=prompt,
                          scopes=scopes, schedule_id=None, schedule_kind=None, status={},
                          chat_id=chat, sender="telegram:42")
    agent = SimpleNamespace(inkbox_server=None, mcp_config={}, manager=SimpleNamespace(store=None),
                            router=None, max_steps=8,
                            _status=lambda ok, error, *a, **k: {"ok": ok, "error": error})
    out = asyncio.run(jevgraph.run(agent, req))
    assert out["ok"] is False   # stopped at the ToolBox on purpose
    return seen


def test_owner_request_reads_every_memory_group(monkeypatch):
    seen = _run_and_capture(monkeypatch, ["memory_read", "blatbot_admin"])
    assert "memory_groups" in seen
    assert seen["memory_groups"] is None   # None = every group, the owner's own request


def test_someone_elses_request_reads_only_its_own_chat(monkeypatch):
    seen = _run_and_capture(monkeypatch, ["memory_read"])
    assert seen["memory_groups"] == [graphmem.group_for("tg:42")]

"""His list in chat (gate/todos.py handle_chat): "what's on my list for <workstream>", "add <x> to <workstream>",
"done with <x>", answered with the list, short, in his own chat only; in a group nothing of the list and never a
workstream's name. A real manager on a throwaway store, the made-up workstreams of
tests/fixtures/instance/private/todos.yaml and made-up names only."""
from __future__ import annotations

import pytest

from inkbox_claude.gate import chatreply, consolechat, settings, todos
from inkbox_claude.gate import workstreams as ws
from tests.test_owner_channel import build


@pytest.fixture(autouse=True)
def _world(monkeypatch, tmp_path):
    monkeypatch.setenv("TODO_LOG", "1")
    monkeypatch.setenv("WORKSTREAM_MODEL", "0")
    monkeypatch.setenv("WORKSTREAM_RULES", str(tmp_path / "no-rules.yaml"))
    ws._RULES_CACHE.clear()

    async def owner(system, text):
        return '{"path": "owner"}'
    todos.CLASSIFY = owner
    yield
    todos.CLASSIFY = None
    settings.bind(None)
    settings.invalidate()


class Session:
    def __init__(self, group=False, mode="telegram"):
        self.group, self.mode, self.said = group, mode, []

    def in_group(self):
        return self.group

    async def send_to_sender(self, text, role="", extra_meta=None):
        self.said.append(text)
        return True


def _seed(store):
    todos.add(store, "Outline the club newsletter", "club", path="owner")
    todos.add(store, "Collect the problem set answers", "school", path="owner")
    todos.add(store, "Draft the investor update", "venture", path="owner")


@pytest.mark.asyncio
async def test_his_list_for_one_workstream_is_that_list_only(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    _seed(m.store)
    s = Session()
    assert await todos.handle_chat(m, s, "what's on my list for club?")
    (said,) = s.said
    assert said.split("\n")[0] == "Club" and "Outline the club newsletter" in said
    assert "problem set" not in said and "investor" not in said and "Venture" not in said


@pytest.mark.asyncio
async def test_add_puts_it_in_the_named_workstream(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    s = Session()
    assert await todos.handle_chat(m, s, "add book the room for Thursday to my club list")
    (e,) = todos.entries(m.store, "Club")
    assert e["title"] == "Book the room for Thursday" or e["title"].lower() == "book the room for thursday"
    assert s.said[0].startswith("Added to Club")


@pytest.mark.asyncio
async def test_add_of_something_the_assistant_may_do_starts_it(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    started = []

    async def submit(gateway, manager, body):
        started.append(body["text"])
        return {"ok": True}
    monkeypatch.setattr(consolechat, "submit", submit)

    async def assistant(system, text):
        return '{"path": "assistant"}'
    todos.CLASSIFY = assistant
    s = Session()
    assert await todos.handle_chat(m, s, "add summarize the seminar readings to school")
    assert started == ["summarize the seminar readings"] and channel.sent == []
    assert "on it" in s.said[0]


@pytest.mark.asyncio
async def test_done_checks_it_off_and_it_stays_in_the_log(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    _seed(m.store)
    s = Session()
    assert await todos.handle_chat(m, s, "done with the club newsletter outline")
    assert todos.entries(m.store, "Club") == []
    assert [e["title"] for e in todos.entries(m.store, "Club", closed=True)] == ["Outline the club newsletter"]
    assert s.said[0].startswith("Checked off: Outline the club newsletter")


@pytest.mark.asyncio
async def test_what_is_not_a_todo_command_goes_on_as_an_ordinary_message(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    _seed(m.store)
    s = Session()
    for text in ("is the newsletter done?", "done with that, thanks", "add Sam to the group chat",
                 "what's on the menu", "#12 yes"):
        assert not await todos.handle_chat(m, s, text), text
    assert s.said == [] and len(todos.entries(m.store, None)) == 3


@pytest.mark.asyncio
async def test_the_stealth_workstream_never_appears_in_a_group_reply(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    _seed(m.store)
    stealth = todos.stealth_names()
    assert stealth == ["Venture"]
    g = Session(group=True)
    for text in ("what's on my list for venture", "what's on my list", "add call the bank to venture",
                 "done with the investor update"):
        assert await todos.handle_chat(m, g, text), text
    assert g.said and all(said == chatreply.GROUP_REFUSAL for said in g.said)
    assert not any(name.lower() in said.lower() for said in g.said for name in stealth + ["investor"])
    # Nothing changed from the group: the line was not added and nothing was checked off.
    assert len(todos.entries(m.store, None)) == 3
    # In his own chat the same question answers with that list.
    own = Session()
    assert await todos.handle_chat(m, own, "what's on my list for venture")
    assert "Draft the investor update" in own.said[0]


@pytest.mark.asyncio
async def test_the_owners_chat_command_reaches_the_log_through_the_manager(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    _seed(m.store)
    from tests.test_owner_channel import TG
    session = m.get(TG)
    assert await m.handle_approver_command(session, "what's on my list for school")
    assert any("Collect the problem set answers" in text for _, text, _, _ in channel.sent)

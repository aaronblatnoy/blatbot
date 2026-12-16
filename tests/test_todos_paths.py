"""The to-do log's two paths (gate/todos.py): a to-do the assistant may do itself starts with no card; one that
needs the owner is forwarded as ONE card through the suggestion card path, never for a family he marked not
wanted, never twice; nothing loosens an approval. A real manager on a throwaway store, a recording channel, the
made-up workstreams of tests/fixtures/instance/private/todos.yaml and made-up names only."""
from __future__ import annotations

import asyncio

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import consolechat, notify, notwanted, ownerroute, settings
from inkbox_claude.gate import suggestions as sg
from inkbox_claude.gate import todos
from inkbox_claude.gate import workstreams as ws
from tests.test_owner_channel import TG, build

DEADLINE = {"key": "example-mail:m-7", "subject": "Quarterly report figures", "detail": "Sam Rivera <sam@example.org>",
            "gist": "Can you send me the quarterly report figures by Friday?"}
NEWS = {"key": "example-mail:m-8", "subject": "Newsletter", "detail": "Lee Park <lee@example.org>",
        "gist": "This month in the neighbourhood garden."}


@pytest.fixture(autouse=True)
def _world(monkeypatch, tmp_path):
    for name in [spec[0] for spec in notify.TOPICS.values()] + [notify.ALL]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GATE_SUGGESTIONS", "1")
    monkeypatch.setenv("TODO_LOG", "1")
    monkeypatch.setenv("TODO_FORWARD", "1")
    monkeypatch.setenv("WORKSTREAM_MODEL", "0")
    monkeypatch.setenv("WORKSTREAM_RULES", str(tmp_path / "no-rules.yaml"))
    ws._RULES_CACHE.clear()
    settings.invalidate()
    yield
    todos.CLASSIFY = None
    settings.bind(None)
    settings.invalidate()


def _manager(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    monkeypatch.setattr(ownerroute, "telegram_ready", lambda mgr: True)
    return m, channel


def _buttons(meta):
    return [b["text"] for row in meta.get("telegram_buttons") or [] for b in row]


@pytest.mark.asyncio
async def test_an_item_that_needs_him_is_one_entry_and_one_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    e = await todos.on_item(m, "mail", DEADLINE, kind="reply", forward_after=0)
    assert e is not None and e["workstream"] == "Work" and (e["path"], e["state"]) == ("owner", "waiting")
    assert len(channel.sent) == 1
    target, text, mode, meta = channel.sent[0]
    assert (target, mode) == (TG, "telegram")
    assert telegram.visible(text).split("\n")[0] == e["title"]
    assert _buttons(meta) == ["Yes", "No", "Edit", "More"]      # the suggestion card's fixed row
    # The same item again, and the next sync of the log: still one entry and one card.
    again = await todos.on_item(m, "mail", DEADLINE, kind="reply", forward_after=0)
    todos.sync(m.store)
    todos.sync(m.store)
    assert again["id"] == e["id"] and len(channel.sent) == 1
    assert [x["id"] for x in todos.entries(m.store, None)] == [e["id"]]


@pytest.mark.asyncio
async def test_plain_news_is_not_a_todo(tmp_path, monkeypatch):
    # The feed triage's own verdict decides: news ("tell") and nothing ("skip") make no entry and no card.
    m, channel = _manager(tmp_path, monkeypatch)
    todos.consider(m, "mail", [NEWS], [{"key": NEWS["key"], "verdict": "tell", "kind": "other", "task": ""}])
    todos.consider(m, "mail", [NEWS], [{"key": NEWS["key"], "verdict": "skip", "kind": "other", "task": ""}])
    await asyncio.sleep(0.05)
    assert todos.entries(m.store, None) == [] and channel.sent == []


@pytest.mark.asyncio
async def test_a_family_he_marked_not_wanted_makes_no_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    # He left an earlier item of the same mail thread without acting: its family is not wanted.
    earlier = {**DEADLINE, "key": "example-mail:m-6", "gist": "The quarterly report figures are attached."}
    assert notwanted.mark(m.store, source="mail", item=earlier, origin="suggestion dismissed") is not None
    e = await todos.on_item(m, "mail", DEADLINE, kind="reply", forward_after=0)
    assert e is not None and e["forwarded"] == "not wanted"          # on his list, and no card
    assert channel.sent == []


@pytest.mark.asyncio
async def test_an_item_already_offered_is_that_one_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    sent = await sg.offer(m, {"kind": "reply", "title": "Send Sam the report figures", "text": "I will gather them.",
                              "task": "Gather the quarterly report figures for Sam.", "why": "Sam's email",
                              "refs": ["mail:example-mail:m-7"]}, origin="event")
    assert len(sent) == 1 and len(channel.sent) == 1
    sg._write(m.store, "INSERT INTO suggestion_items(key, considered_at, suggestion_id) VALUES(?,?,?)",
              (sg.item_key("mail", DEADLINE), 0.0, sent[0]))
    e = await todos.on_item(m, "mail", DEADLINE, kind="reply", forward_after=0)
    todos.sync(m.store)
    assert len(channel.sent) == 1                                   # no second card
    assert len(todos.entries(m.store, None)) == 1 and e["card_request_id"] == sent[0]


@pytest.mark.asyncio
async def test_a_line_the_assistant_may_do_runs_with_no_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    submitted = []

    async def submit(gateway, manager, body):
        submitted.append(body)
        return {"ok": True}
    monkeypatch.setattr(consolechat, "submit", submit)

    async def model(system, text):
        return '{"path": "assistant"}'
    todos.CLASSIFY = model
    before = {r.id for r in m.store.requests_in_state("approved")} if hasattr(m.store, "requests_in_state") else set()
    e = await todos.add_line(m, "draft the club newsletter outline", "club")
    assert (e["path"], e["state"], e["forwarded"]) == ("bot", "doing", "started")
    assert channel.sent == []                                       # no card
    # It went in as his own message through his inbox: the same holds as anything he types, so a write or a
    # send inside it still asks him. The log itself granted nothing and approved nothing.
    assert submitted == [{"text": "draft the club newsletter outline", "client_id": f"todo-{e['id']}"}]
    assert not any(k in submitted[0] for k in ("scopes", "approved", "state"))
    after = {r.id for r in m.store.requests_in_state("approved")} if hasattr(m.store, "requests_in_state") else set()
    assert after == before
    # Started twice: still one start.
    assert await todos.start(m, e["id"]) is False and len(submitted) == 1


@pytest.mark.asyncio
async def test_a_line_that_is_his_is_kept_on_his_list_with_no_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)

    async def submit(gateway, manager, body):
        raise AssertionError("his own line is never started")
    monkeypatch.setattr(consolechat, "submit", submit)

    async def model(system, text):
        return '{"path": "owner"}'
    todos.CLASSIFY = model
    e = await todos.add_line(m, "call the landlord about the lease", "venture")
    assert (e["path"], e["state"]) == ("owner", "todo") and channel.sent == []


@pytest.mark.asyncio
async def test_a_failed_judgment_keeps_the_line_his(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)

    async def model(system, text):
        raise RuntimeError("model down")
    todos.CLASSIFY = model
    e = await todos.add_line(m, "look into the venue options", "club")
    assert e["path"] == "owner" and channel.sent == []


@pytest.mark.asyncio
async def test_forwarding_off_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("TODO_FORWARD", "0")
    m, channel = _manager(tmp_path, monkeypatch)
    e = await todos.on_item(m, "mail", DEADLINE, kind="reply", forward_after=0)
    assert e is not None and e["forwarded"] == "off" and channel.sent == []

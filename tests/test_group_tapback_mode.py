"""A tapback in a group obeys the room's response mode, the same as a message does.

Inkbox delivers every tapback in a conversation the line is in, including one a
member puts on another member's message. Before this, a group tapback skipped the
mode check, ran as a direct chat with the person who tapped, and its reply was
posted into the group. Uses a throwaway sqlite store; nothing is sent anywhere."""

from __future__ import annotations

import asyncio
import json
import types

import pytest

from inkbox_claude import gateway
from inkbox_claude.config import BridgeConfig
from inkbox_claude.gate.store import Store

GROUP = "imessage:imconv-group"


@pytest.fixture(autouse=True)
def fake_web(monkeypatch):
    def json_response(payload):
        return types.SimpleNamespace(text=json.dumps(payload), payload=payload)
    monkeypatch.setattr(gateway, "web", types.SimpleNamespace(json_response=json_response))


class _FakeSession:
    def __init__(self):
        self.inbound = []

    async def handle_inbound(self, text, mode, meta):
        self.inbound.append((text, mode, meta))


class _FakeSessions:
    def __init__(self, store):
        self.by_id = {}
        self.store = store

    def get(self, chat_id):
        return self.by_id.setdefault(chat_id, _FakeSession())


def _gw(tmp_path, *, lookup=None):
    store = Store(str(tmp_path / "gate.db"))
    gw = gateway.InkboxGateway(BridgeConfig(require_signature=False, allow_all_users=True))
    gw.sessions = _FakeSessions(store)

    async def no_contact(**_kwargs):
        return None

    async def summary(_conversation_id):
        return lookup

    gw._resolve_contact_full = no_contact
    gw._lookup_imessage_conversation_summary = summary
    return gw, store


def _tapback(reaction="question", target="im-target-1", conversation="imconv-group", rid="react-1"):
    return {"data": {
        "reaction": {
            "id": rid,
            "direction": "inbound",
            "remote_number": "+15551112222",
            "conversation_id": conversation,
            "target_message_id": target,
            "reaction": reaction,
        },
        "contacts": [{"id": "contact-9"}],
    }}


def _known_group(store, mode=""):
    store.set_thread(GROUP, "idle", "imessage", {"conversation_kind": "group", "conversation_id": "imconv-group"})
    if mode:
        store.set_response_mode(GROUP, mode)


def _own_message(store, provider_id):
    row = store.add_outbox(GROUP, "imconv-group", "imessage", "an answer", {}, "reply")
    store.set_outbox_state(row, "sent", provider_message_id=provider_id)


def _woken(gw):
    return {chat_id: s.inbound for chat_id, s in gw.sessions.by_id.items() if s.inbound}


def test_tapback_in_a_mention_room_wakes_nothing(tmp_path):
    gw, store = _gw(tmp_path)
    _known_group(store, "mention")
    _own_message(store, "im-target-1")      # even on Blatbot's own message

    resp = asyncio.run(gw._on_imessage_reaction_received(_tapback()))

    assert _woken(gw) == {}
    assert resp.payload["mode"] == "blocked"


def test_tapback_in_a_never_configured_room_wakes_nothing(tmp_path):
    gw, store = _gw(tmp_path)
    _known_group(store)                     # unset -> the mention default

    asyncio.run(gw._on_imessage_reaction_received(_tapback()))

    assert _woken(gw) == {}


def test_tapback_in_a_silent_room_wakes_nothing(tmp_path):
    gw, store = _gw(tmp_path)
    _known_group(store, "silent")
    _own_message(store, "im-target-1")

    asyncio.run(gw._on_imessage_reaction_received(_tapback()))

    assert _woken(gw) == {}


def test_tapback_on_someone_elses_message_in_a_natural_room_wakes_nothing(tmp_path):
    gw, store = _gw(tmp_path)
    _known_group(store, "natural")          # the target is not a message Blatbot sent

    asyncio.run(gw._on_imessage_reaction_received(_tapback()))

    assert _woken(gw) == {}


def test_tapback_on_its_own_message_in_a_natural_room_runs_as_the_group(tmp_path):
    gw, store = _gw(tmp_path)
    _known_group(store, "natural")
    _own_message(store, "im-target-1")

    asyncio.run(gw._on_imessage_reaction_received(_tapback()))

    woken = _woken(gw)
    assert list(woken) == [GROUP]           # the room's own thread, never the person's direct chat
    body, mode, meta = woken[GROUP][0]
    assert mode == "imessage"
    assert meta["conversation_kind"] == "group"
    assert meta["conversation_id"] == "imconv-group"
    assert "reaction=question" in body


def test_group_is_recognised_from_the_conversation_lookup_when_the_store_has_not_seen_it(tmp_path):
    gw, _store = _gw(tmp_path, lookup={"id": "imconv-new", "is_group": True,
                                       "participants": ["+15551112222", "+15553334444"]})

    resp = asyncio.run(gw._on_imessage_reaction_received(_tapback(conversation="imconv-new")))

    assert _woken(gw) == {}
    assert resp.payload["mode"] == "blocked"


def test_tapback_in_a_direct_chat_is_unchanged(tmp_path):
    gw, _store = _gw(tmp_path)

    asyncio.run(gw._on_imessage_reaction_received(_tapback(conversation="imconv-direct")))

    woken = _woken(gw)
    assert list(woken) == ["contact-9"] or list(woken) == ["imessage:imconv-direct"]
    body, _mode, meta = next(iter(woken.values()))[0]
    assert "reaction=question" in body
    assert meta.get("conversation_kind") != "group"

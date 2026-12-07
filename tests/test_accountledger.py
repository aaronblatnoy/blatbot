"""Account ledger: who counts as the team, which chats are written, transcript episodes, cursors,
the do_brain refusal, and that the reader is read-only. Every name and id here is invented."""

from __future__ import annotations

import asyncio

import pytest

from inkbox_claude import accountledger as al
from inkbox_claude.gate import graphmem

A, B, C = 101, 102, 103          # people holding the team role
X, Y, Z = 201, 202, 203          # others

PEOPLE = [
    {"role": "team mate", "contacts": [{"kind": "telegram", "value": str(A)}]},
    {"role": "team mate, board", "contacts": [{"kind": "telegram", "value": str(B)},
                                              {"kind": "email", "value": "b@example.com"}]},
    {"role": "team mate", "contacts": [{"kind": "telegram", "value": str(C)}]},
    {"role": "general", "contacts": [{"kind": "telegram", "value": str(Z)}]},
]


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("ACCOUNT_LEDGER_ROLES", "team mate")
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.delenv("ACCOUNT_LEDGER_EXCLUDE", raising=False)


def test_role_ids_take_only_role_holders_telegram_contacts():
    assert al.role_telegram_ids(PEOPLE, {"team mate"}) == {A, B, C}
    assert al.role_telegram_ids(PEOPLE, {"nobody"}) == set()


def test_team_grows_by_members_of_groups_with_two_anchors():
    dialogs = [
        {"id": -1, "title": "Work group", "kind": "group"},
        {"id": -2, "title": "One anchor", "kind": "group"},
        {"id": X, "title": "X", "kind": "dm"},
        {"id": Y, "title": "Y", "kind": "dm"},
        {"id": -3, "title": "Friends", "kind": "group"},
        {"id": -4, "title": "News", "kind": "channel"},
        {"id": 999, "title": "Some bot", "kind": "bot"},
        {"id": A, "title": "A", "kind": "dm"},
    ]
    members = {"-1": [A, B, X], "-2": [C, Y], "-3": [Z], "-4": [A]}
    team, chosen = al.select(dialogs, members, {A, B, C})
    assert team == {A, B, C, X}
    ids = [d["id"] for d in chosen]
    assert ids == [-1, -2, X, A]            # Y only shares a one-anchor group; channels, bots, others out


def test_patient_data_titles_are_never_chosen():
    dialogs = [{"id": -9, "title": "Orlando Derm front desk", "kind": "group"},
               {"id": -8, "title": "Availity auths", "kind": "group"}]
    _team, chosen = al.select(dialogs, {"-9": [A], "-8": [A]}, {A})
    assert chosen == []


def _m(i, at, who="Ann", text="hello"):
    return {"id": i, "at": at, "sender_name": who, "text": text, "media": ""}


def test_chunks_split_by_day_and_size(monkeypatch):
    day1 = 1796600000.0
    msgs = [_m(1, day1), _m(2, day1 + 60), _m(3, day1 + 86400 * 2)]
    runs = al.chunks(msgs)
    assert [[m["id"] for m in r] for r in runs] == [[1, 2], [3]]
    monkeypatch.setattr(al, "EPISODE_CHARS", 30)
    assert len(al.chunks([_m(1, day1, text="x" * 25), _m(2, day1 + 1, text="y" * 25)])) == 2


def test_episode_shape_and_name_never_resolves_to_a_message_row():
    ep = al.episode({"id": -5, "title": "Work group", "kind": "group"},
                    [_m(7, 1796600000.0, "Ann", "the deck is due Friday"), _m(9, 1796600100.0, "Bo", "")])
    msg = ep["messages"][0]
    assert ep["group_id"] == graphmem.SHARED_GROUP
    assert msg["name"] == "tgacct--5-7-9"
    assert "Ann: the deck is due Friday" in msg["content"] and "group chat Work group" in msg["content"]
    # The provenance rule maps only msg-<row id> episodes to chats, so no other reader sees these.
    assert graphmem.message_ids([{"episodes": [msg["name"]]}]) == []
    assert al.episode({"id": 1, "title": "t", "kind": "dm"}, [_m(1, 1796600000.0, text="")]) is None


class FakeReader(al.Reader):
    def __init__(self, dialogs, members, messages):
        self._d, self._mem, self._msgs = dialogs, members, messages
        self.calls = []

    async def dialogs(self, fresh, limit):
        self.calls.append(("dialogs", sorted(fresh)))
        return {"dialogs": self._d, "members": {k: v for k, v in self._mem.items() if k not in fresh}}

    async def read(self, chat, after, limit):
        self.calls.append(("read", chat, after))
        return [m for m in self._msgs.get(chat, []) if m["id"] > after][:limit]

    def send(self, *a, **k):
        raise AssertionError("the ledger never sends")


def test_sweep_writes_new_messages_once_and_moves_cursors():
    t0 = 1796600000.0
    reader = FakeReader(
        dialogs=[{"id": -1, "title": "Work group", "kind": "group", "top_id": 3},
                 {"id": X, "title": "X", "kind": "dm", "top_id": 2}],
        members={"-1": [A, B, X]},
        messages={-1: [_m(1, t0), _m(2, t0 + 5), _m(3, t0 + 10)], X: [_m(1, t0), _m(2, t0 + 3)]})
    posted = []
    state = al.load_state()
    asyncio.run(al.sweep(PEOPLE, reader, state, post=lambda ep: posted.append(ep) or True, now=t0))
    assert len(posted) == 2
    assert state["cursors"] == {"-1": 3, str(X): 2}
    al.save_state(state)
    # Nothing new: no read, no write; the member list is still fresh and not re-fetched.
    reader.calls.clear()
    state = al.load_state()
    asyncio.run(al.sweep(PEOPLE, reader, state, post=lambda ep: posted.append(ep) or True, now=t0 + 60))
    assert len(posted) == 2
    assert reader.calls == [("dialogs", ["-1"])]


def test_failed_write_keeps_cursor_for_retry():
    t0 = 1796600000.0
    reader = FakeReader(dialogs=[{"id": A, "title": "A", "kind": "dm", "top_id": 1}], members={},
                        messages={A: [_m(1, t0)]})
    state = al.load_state()
    asyncio.run(al.sweep(PEOPLE, reader, state, post=lambda ep: False, now=t0))
    assert state["cursors"] == {}
    assert state["last"]["errors"] == 1


def test_sweep_respects_the_per_sweep_budget(monkeypatch):
    monkeypatch.setattr(al, "MAX_EPISODES_PER_SWEEP", 2)
    t0 = 1796600000.0
    msgs = [_m(i, t0 + 86400 * i) for i in range(1, 6)]          # five separate days
    reader = FakeReader(dialogs=[{"id": A, "title": "A", "kind": "dm", "top_id": 5}], members={},
                        messages={A: msgs})
    posted = []
    state = al.load_state()
    asyncio.run(al.sweep(PEOPLE, reader, state, post=lambda ep: posted.append(ep) or True, now=t0))
    assert len(posted) == 2 and state["cursors"] == {str(A): 2}


def test_refuses_when_memory_is_the_team_brain(monkeypatch):
    monkeypatch.setenv("ACCOUNT_LEDGER", "1")
    monkeypatch.setenv("GRAPHITI_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("MEMORY_BACKEND", "graphiti")
    assert al.enabled()
    monkeypatch.setenv("MEMORY_BACKEND", "do_brain")
    monkeypatch.setenv("DO_BRAIN_KEY", "k")
    assert not al.enabled()
    ep = {"group_id": graphmem.SHARED_GROUP, "messages": []}
    assert graphmem.write_now(ep) is False
    monkeypatch.setenv("ACCOUNT_LEDGER", "0")
    monkeypatch.setenv("MEMORY_BACKEND", "graphiti")
    assert not al.enabled()


def test_reader_scripts_are_read_only():
    for script in (al._DIALOGS_SCRIPT, al._READ_SCRIPT):
        for word in ("send_message", "send_file", "send_read_acknowledge", "mark_read", "delete",
                     "edit_message", "forward"):
            assert word not in script

"""Account ledger: who counts as the team, which chats are written, transcript episodes, cursors,
the team_brain refusal, and that the reader is read-only. Every name and id here is invented."""

from __future__ import annotations

import asyncio

import pytest

from inkbox_claude import accountledger as al
from inkbox_claude.gate import graphmem

A, B, C = 101, 102, 103          # people holding the team role
X, Y, Z = 201, 202, 203          # others

# A and B also hold the brain team's role (al.TEAM); C is on the inbox feed's role only.
PEOPLE = [
    {"role": "team mate, cobalt", "contacts": [{"kind": "telegram", "value": str(A)}]},
    {"role": "team mate, board, cobalt", "contacts": [{"kind": "telegram", "value": str(B)},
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


def test_brain_takes_only_role_holders_dms_and_groups_with_two_of_them():
    dialogs = [
        {"id": -1, "title": "Work group", "kind": "group"},        # A, B, X: two holders
        {"id": -2, "title": "One holder", "kind": "group"},        # A and strangers
        {"id": -3, "title": "Listed group", "kind": "group"},      # its own id is on the role
        {"id": X, "title": "X", "kind": "dm"},                      # a member of a team group
        {"id": C, "title": "C", "kind": "dm"},                      # feed role only
        {"id": A, "title": "A", "kind": "dm"},
        {"id": -4, "title": "Riverton Derm front desk", "kind": "group"},
    ]
    members = {"-1": [A, B, X], "-2": [A, Y, Z], "-3": [Z], "-4": [A, B]}
    chosen = al.team_select(dialogs, members, {A, B, -3})
    assert [d["id"] for d in chosen] == [-1, -3, A]
    access = al.access_list(chosen, members)
    assert access == {"-1": {"team": "cobalt", "members": [A, B, X], "title": "Work group"},
                      "-3": {"team": "cobalt", "members": [Z], "title": "Listed group"},
                      str(A): {"team": "cobalt", "members": [A], "title": "A"}}
    # The wide inbox selection is unchanged.
    _team, wide = al.select(dialogs, members, {A, B, C})
    assert {d["id"] for d in wide} >= {-1, -2, X, C, A}


def test_patient_data_titles_are_never_chosen():
    dialogs = [{"id": -9, "title": "Riverton Derm front desk", "kind": "group"},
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
    assert "access team:cobalt" in msg["source_description"]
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
    # The group (two role holders) is written; the direct chat with X (not on the role) is not.
    assert len(posted) == 1
    assert state["cursors"] == {"-1": 3}
    assert set(state["access"]) == {"-1"} and state["access"]["-1"]["members"] == [A, B, X]
    al.save_state(state)
    # Nothing new: no read, no write; the member list is still fresh and not re-fetched.
    reader.calls.clear()
    state = al.load_state()
    asyncio.run(al.sweep(PEOPLE, reader, state, post=lambda ep: posted.append(ep) or True, now=t0 + 60))
    assert len(posted) == 1
    assert reader.calls == [("dialogs", ["-1"])]
    # Someone leaves the role: the group is off the brain list at the next sweep.
    asyncio.run(al.sweep(PEOPLE, reader, state, post=lambda ep: posted.append(ep) or True, now=t0 + 120,
                         team_people=PEOPLE[:1]))
    assert state["access"] == {}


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
    monkeypatch.setenv("MEMORY_BACKEND", "team_brain")
    monkeypatch.setenv("TEAM_BRAIN_KEY", "k")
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


def test_events_have_independent_cursor_context_and_first_run_cutoff(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from inkbox_claude.gate import feeds, settings
    from inkbox_claude.gate.store import Store
    store = Store(str(tmp_path / 'events.db'))
    settings.bind(store)
    monkeypatch.setenv('GATE_FEEDS', '1')
    monkeypatch.setenv('FEEDS_OFF', '')
    events = []
    class Gateway:
        down = False
        def _ensure_inbox(self): return self
        def submit(self, *args, **kwargs):
            if self.down: raise RuntimeError('down')
            events.append(args[5])
        async def send(self): pass
    gateway = Gateway()
    manager = SimpleNamespace(store=store, send_fn=gateway.send)
    t0 = 1796600000.0
    def msg(i, at, out=False):
        return {**_m(i, at, 'Dana', f'line {i}'), 'out': out}
    reader = FakeReader([{'id': A, 'title': 'Project chat', 'kind': 'dm', 'top_id': 1}], {},
                        {A: [msg(1, t0 - 1)]})
    state = al.load_state()
    try:
        asyncio.run(al.sweep(PEOPLE, reader, state, post=lambda ep: False, now=t0, manager=manager))
        assert not events and state['events_started_at'] == t0 and state['cursors'] == {}
        reader._msgs[A] += [msg(2, t0 + 1, True), msg(3, t0 + 2)]
        reader._d[0]['top_id'] = 3
        asyncio.run(al.sweep(PEOPLE, reader, state, post=lambda ep: False, now=t0 + 10, manager=manager))
        assert len(events) == 1 and [i['key'] for i in events[0]['items']] == [f'{A}:3']
        assert 'line 1' in events[0]['items'][0]['detail'] and 'line 2' in events[0]['items'][0]['detail']
        assert state['event_cursors'][str(A)] == 3 and state['cursors'] == {}
        # Inbox outage does not stop graph writes, and delivery retries independently.
        gateway.down = True
        reader._msgs[A].append(msg(4, t0 + 15))
        reader._d[0]['top_id'] = 4
        asyncio.run(al.sweep(PEOPLE, reader, state, post=lambda ep: True, now=t0 + 20, manager=manager))
        assert state['cursors'][str(A)] == 4 and state['event_cursors'][str(A)] == 3
        gateway.down = False
        asyncio.run(al.sweep(PEOPLE, reader, state, post=lambda ep: True, now=t0 + 30, manager=manager))
        assert len(events) == 2 and events[1]['items'][0]['key'] == f'{A}:4'
        # Messages from the owner, too old, future-dated, or without an outgoing flag fail closed.
        reader._msgs[A] += [msg(5, t0 + 40, True), msg(6, t0 + 41), msg(7, t0 + 20000),
                            _m(8, t0 + 10000)]
        reader._d[0]['top_id'] = 8
        asyncio.run(al.sweep(PEOPLE, reader, state, post=lambda ep: True, now=t0 + 10001, manager=manager))
        assert len(events) == 2
        al.save_state(state)
        assert al.load_state()['events_started_at'] == t0
    finally:
        settings.bind(None)
        settings.invalidate()
        store._db.close()


def test_events_are_not_limited_by_graph_backfill_budget(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from inkbox_claude.gate import feeds
    monkeypatch.setattr(al, 'MAX_EPISODES_PER_SWEEP', 0)
    monkeypatch.setattr(feeds.settings, 'get', lambda key: True if key == 'GATE_FEEDS' else '')
    submit = AsyncMock()
    monkeypatch.setattr(feeds, 'submit', submit)
    state = {**al.load_state(), 'events_started_at': 100}
    reader = FakeReader([{'id': A, 'title': 'Team', 'kind': 'dm', 'top_id': 1}], {},
                        {A: [{**_m(1, 101), 'out': False}]})
    asyncio.run(al.sweep(PEOPLE, reader, state, now=110, manager=SimpleNamespace()))
    assert submit.call_args.args[2][0]['key'] == f'{A}:1'
    assert state['cursors'] == {}


def test_event_burst_paging_retains_all_keys_and_five_context_lines(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from inkbox_claude.gate import feeds
    monkeypatch.setattr(al, 'READ_LIMIT', 7)
    monkeypatch.setattr(al, 'MAX_EPISODES_PER_SWEEP', 0)
    monkeypatch.setattr(feeds.settings, 'get', lambda key: True if key == 'GATE_FEEDS' else '')
    submit = AsyncMock()
    monkeypatch.setattr(feeds, 'submit', submit)
    state = {**al.load_state(), 'events_started_at': 100}
    reader = FakeReader([{'id': A, 'title': 'Team', 'kind': 'dm', 'top_id': 23}], {},
                        {A: [{**_m(i, 100 + i, 'Dana', f'line-{i}'), 'out': False} for i in range(1, 24)]})
    asyncio.run(al.sweep(PEOPLE, reader, state, now=150, manager=SimpleNamespace()))
    items = submit.call_args.args[2]
    assert len(items) == 23 and state['event_cursors'][str(A)] == 23
    assert len(items[-1]['detail'].splitlines()) == 6
    assert 'line-17' not in items[-1]['detail'] and 'line-18' in items[-1]['detail']

"""A message of his goes on the task it is part of; a new task is made only for a different matter
(gate/taskjoin.py, gate/understand.py). The model is never called. Every name and message is invented."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude.gate import scopes as scopesmod
from inkbox_claude.gate import taskjoin, understand

from test_convrecord import owner_session
from test_sent_context import make_manager
from test_understand import decision, model, switch  # noqa: F401 - `model` is a fixture

READ = "cobalt_google_read"


async def _say(m, s, words, n=1):
    await s.handle_inbound(words, "telegram", dict(s.reply_meta))
    for _ in range(300):
        await asyncio.sleep(0.01)
        if len(m.executor.ran) >= n and all(m.store.get_request(r).state in ("done", "failed") for r in m.executor.ran):
            return


def _tasks(m):
    return [m.store.task_id_for_request(r) for r in m.executor.ran]


def _two(tmp_path, monkeypatch, model, second, *, between=None):
    """Two messages of his in a row: the first asks for something, `second` is what the reading says of the next."""
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "on")

    async def go():
        s = owner_session(m)
        model["answer"] = decision(wants="work", reads=[READ], name="Read Sam's latest email",
                                   context="Read the newest email from Sam Ortiz.")
        await _say(m, s, "read sam's most recent email", 1)
        if between:
            between(m)
        model["answer"] = decision(wants="work", name="Find the email at his other address",
                                   context="He sent it to the other address.", **second)
        await _say(m, s, "he sent it to my other address", 2)
    asyncio.run(go())
    assert len(m.executor.ran) == 2, [t for _, t, *_ in sent]
    return m


def test_the_next_message_in_a_sitting_continues_the_task_and_keeps_what_it_could_read(tmp_path, monkeypatch, model):
    m = _two(tmp_path, monkeypatch, model, {})
    first, second = _tasks(m)
    assert first == second
    assert READ in (m.store.get_request(m.executor.ran[1]).scopes or [])        # the mailbox the first ask read
    assert len(m.store.requests_for_task(first)) == 2


def test_new_is_the_only_thing_that_starts_another_task_in_a_sitting(tmp_path, monkeypatch, model):
    m = _two(tmp_path, monkeypatch, model, {"task": "new"})
    first, second = _tasks(m)
    assert first != second
    assert READ not in (m.store.get_request(m.executor.ran[1]).scopes or [])


def test_a_task_the_reading_names_is_used_whatever_the_time(tmp_path, monkeypatch, model):
    def later(m):
        rid = m.executor.ran[0]
        model["first"] = m.store.task_id_for_request(rid)
        m.store._conn.execute("UPDATE requests SET created_at = ?, updated_at = ? WHERE id = ?",
                              (time.time() - 5 * 3600, time.time() - 5 * 3600, rid)) if hasattr(m.store, "_conn") else None
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "on")

    async def go():
        s = owner_session(m)
        model["answer"] = decision(wants="work", reads=[READ], name="Read Sam's latest email", context="Read it.")
        await _say(m, s, "read sam's most recent email", 1)
        tid = m.store.task_id_for_request(m.executor.ran[0])
        model["answer"] = decision(wants="work", name="Find it at his other address", context="The other address.",
                                   task=f"T{tid}")
        await _say(m, s, "he sent it to my other address", 2)
    asyncio.run(go())
    first, second = _tasks(m)
    assert first == second


def test_a_task_that_is_not_this_conversations_names_nothing():
    class Rec:
        tasks = [{"id": 7, "state": "done"}, {"id": 9, "state": "closed"}]
    assert taskjoin.named({"task": "T7"}, Rec) == (7, False)
    assert taskjoin.named({"task": " t 7 "}, Rec) == (7, False)
    assert taskjoin.named({"task": "T9"}, Rec) == (None, False)         # closed
    assert taskjoin.named({"task": "T55"}, Rec) == (None, False)        # another conversation's
    assert taskjoin.named({"task": "New"}, Rec) == (None, True)
    assert taskjoin.named({}, Rec) == (None, False)


def _store_with_ask(tmp_path, *, state="done", age=60.0, status=None):
    m, _ = make_manager(tmp_path)
    task = m.store.create_task("Read Sam's latest email")
    req = m.store.create_request(chat_id="owner", sender="owner", sender_name="", mode="telegram", subject="",
                                 original_message="read sam's most recent email", summary="Read Sam's latest email",
                                 scopes=[READ], prompt="p", state="approved", task_id=task["id"], inbound_id=1)
    m.store.set_state(req.id, state, status=status or {"ok": state == "done"})
    return m, task, req, time.time() + age


def test_the_default_stops_when_the_sitting_is_over_or_the_work_is_not_ended(tmp_path):
    m, task, req, now = _store_with_ask(tmp_path)
    assert taskjoin.sitting_task(m.store, "owner", now) == task["id"]
    assert taskjoin.sitting_task(m.store, "owner", now + taskjoin.SITTING_S + 120) is None      # the sitting is over
    assert taskjoin.sitting_task(m.store, "someone-else", now) is None                          # another chat
    for state in ("running", "pending", "rejected", "expired"):
        m.store.set_state(req.id, state, status={})
        assert taskjoin.sitting_task(m.store, "owner", now) is None, state
    m.store.set_state(req.id, "failed", status={"ok": False})
    assert taskjoin.sitting_task(m.store, "owner", now) == task["id"]                           # "try again" joins it


def test_a_task_he_ended_himself_or_a_prepared_item_is_never_the_default(tmp_path):
    m, task, req, now = _store_with_ask(tmp_path)
    m.store.set_task_state(task["id"], "done", by="owner", why="he said so")
    assert taskjoin.sitting_task(m.store, "owner", now) is None
    m2, task2, req2, now2 = _store_with_ask(tmp_path / "b", status={"ok": True, "prepare": {"kind": "feed"}})
    assert taskjoin.sitting_task(m2.store, "owner", now2) is None


def test_only_reads_are_carried_and_only_from_this_sitting(tmp_path, monkeypatch):
    m, task, req, now = _store_with_ask(tmp_path)
    write = next((k for k, v in scopesmod.SCOPES.items() if not v.get("read")), None)
    assert (scopesmod.SCOPES.get(READ) or {}).get("read") is True and write
    m.store.create_request(chat_id="owner", sender="owner", sender_name="", mode="telegram", subject="",
                           original_message="send it", summary="Send it", scopes=[write, READ, "not_a_scope"],
                           prompt="p2", state="approved", task_id=task["id"], inbound_id=2)
    assert taskjoin.carried_reads(m.store, task["id"], now) == [READ]
    assert taskjoin.carried_reads(m.store, task["id"], now + taskjoin.CARRY_S + 600) == []
    assert taskjoin.carried_reads(m.store, 10 ** 6, now) == []


def test_what_is_carried_stays_inside_one_workstream(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from inkbox_claude.gate import workscope
    m, task, req, now = _store_with_ask(tmp_path)                  # an ask whose workstream was never named
    other = next(k for k, v in scopesmod.SCOPES.items()
                 if v.get("read") and k != READ and k not in scopesmod.NO_AUTOMATIC_SCOPES)
    guess = m.store.create_request(chat_id="owner", sender="owner", sender_name="", mode="telegram", subject="",
                                   original_message="read his latest email", summary="Read his latest email",
                                   scopes=[other, READ], prompt="p2", state="approved", task_id=task["id"], inbound_id=2)
    m.store.set_state(guess.id, "failed", status={"ok": False, "understood": {"workstream": "Harbor"}})
    assert taskjoin.carried_reads(m.store, task["id"], now) == [READ]    # a failed try's guesses are never handed on
    m.store.set_state(guess.id, "done", status={"ok": True, "understood": {"workstream": "Harbor"}})
    assert set(taskjoin.carried_reads(m.store, task["id"], now)) == {READ, other}       # not siloed: all of it
    monkeypatch.setattr(workscope, "active", lambda rules=None: True)
    monkeypatch.setattr(workscope, "silos", lambda rules=None: {"Harbor": [], "Club": []})
    monkeypatch.setattr(workscope, "plan_for", lambda streams, how, writes, rules=None: SimpleNamespace(
        keeps=lambda scope: scope == (READ if streams == ["Harbor"] else other)))
    # The first ask guessed at another workstream's mailbox: it is not handed on to work of this workstream.
    assert taskjoin.carried_reads(m.store, task["id"], now, stream="harbor") == [READ]
    assert taskjoin.carried_reads(m.store, task["id"], now, stream="Club") == [other]
    assert taskjoin.carried_reads(m.store, task["id"], now) == [READ]          # no workstream named: the ask's own
    assert taskjoin.carried_reads(m.store, task["id"], now, stream="Nowhere") == []
    never = next(iter(scopesmod.NO_AUTOMATIC_SCOPES), None)
    if never and (scopesmod.SCOPES.get(never) or {}).get("read"):
        named = m.store.create_request(chat_id="owner", sender="owner", sender_name="", mode="telegram", subject="",
                                       original_message="x", summary="x", scopes=[never], prompt="p3", state="approved",
                                       task_id=task["id"], inbound_id=3)
        m.store.set_state(named.id, "done", status={"ok": True})
        monkeypatch.setattr(workscope, "active", lambda rules=None: False)
        assert never not in taskjoin.carried_reads(m.store, task["id"], now)


def test_the_reading_is_asked_which_task_and_told_when_to_say_new():
    for words in ('"task":', "different matter", "one sitting"):
        assert words in understand.SYSTEM

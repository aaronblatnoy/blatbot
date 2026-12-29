"""A deadline or a priority the owner states when he asks for something goes on its task (gate/task.py `stated`,
gate/understand.py): the reading names them, code keeps only what his own words carry. The model is never called.
Every name and message is invented."""
from __future__ import annotations

import asyncio
from datetime import datetime

import pytest

from inkbox_claude.gate import chatreply, todos
from inkbox_claude.gate import task as taskmod

from test_convrecord import owner_session
from test_sent_context import make_manager
from test_understand import decision, model, settle, switch  # noqa: F401 - `model` is a fixture

NOW = datetime(2027, 3, 3, 10, 0, tzinfo=chatreply._local(0, "").tzinfo).timestamp()      # a Wednesday


def _day(at):
    return chatreply._local(at, "").strftime("%Y-%m-%d %H:%M")


def test_his_words_carry_it_or_it_is_dropped():
    said = "send Sam the courier totals by Friday, it's urgent"
    got = taskmod.stated(said, "Friday", "urgent", NOW)
    assert _day(got["due_at"]) == "2027-03-05 23:59" and got["priority"] == "urgent"
    assert taskmod.stated(said, "friday", None, NOW).keys() == {"due_at"}
    assert taskmod.stated("can you do this before 3/12? no rush", "3/12", "low", NOW) == {
        "due_at": todos.when_day("3/12", NOW), "priority": "low"}
    # A day or a priority his message does not say is never kept, whatever the reading returned.
    for due, priority in (("Monday", "high"), ("soon", "urgent "), ("2027-03-05", ""), ("fri", "low"), (5, 3), (None, None)):
        assert taskmod.stated("send Sam the courier totals by Friday", due, priority, NOW) == {}, (due, priority)
    assert taskmod.stated("look into the friday numbers", "the friday numbers", "", NOW) == {}


@pytest.mark.parametrize("message,answer,want", [
    ("send sam the courier totals by tomorrow, it's urgent", {"due": "tomorrow", "priority": "urgent"}, {"due_at", "priority"}),
    ("send sam the courier totals", {"due": "tomorrow", "priority": "urgent"}, set()),
    ("send sam the courier totals whenever", {"priority": "low"}, {"priority"}),
    ("send sam the courier totals", {}, set()),
])
def test_what_he_states_when_he_asks_goes_on_the_task(tmp_path, monkeypatch, model, message, answer, want):
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "on")
    model["answer"] = decision(wants="work", reads=["cobalt_google_read"], name="Send Sam the courier totals",
                               context="Send the totals to Sam Ortiz.", **answer)

    async def go():
        s = owner_session(m)
        await s.handle_inbound(message, "telegram", dict(s.reply_meta))
        await settle(m)
    asyncio.run(go())
    assert m.executor.ran, [t for _, t, *_ in sent]
    task = m.store.get_task(m.store.task_id_for_request(m.executor.ran[0]))
    assert {k for k in task.meta if k in taskmod.FIELDS} == want
    if "priority" in want:
        assert task.priority == answer["priority"]


def test_the_reading_is_asked_for_both_and_told_never_to_work_one_out():
    from inkbox_claude.gate import understand
    for words in ('"due":', '"priority":', "never work one out"):
        assert words in understand.SYSTEM

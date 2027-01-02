"""A stop from the owner ends the whole piece of work it is about, wherever its runs were started, and a message about
work under way goes into that work instead of starting it a second time. Every name is invented; no model, no network."""

from __future__ import annotations

import asyncio

import pytest

from inkbox_claude.gate import askcard, dmfloor, runguard, wording

from test_convrecord import TG, owner_session
from test_gate import HoldingExecutor
from test_sent_context import OWNER_TG, make_manager
from test_understand import decision, model, switch  # noqa: F401 - model is a fixture
from tests.quiet import until_quiet

GROUP = "tg:-100200300"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    runguard.reset()
    dmfloor.reset()
    monkeypatch.setattr(dmfloor, "LATER_S", 0.01)


@pytest.fixture
def gate(tmp_path, monkeypatch):
    m, sent = make_manager(tmp_path)
    m.executor = HoldingExecutor()
    m.settled = []

    async def settle(manager, rid, line):
        m.settled.append((rid, line))
        return True
    monkeypatch.setattr(askcard, "settle", settle)
    return m, sent


def work(m, task, *, chat=TG, state="running", summary="Draft the lease letter", sender=f"telegram:{OWNER_TG}", **status):
    n = len(m.store.recent_requests(limit=100)) + 1
    r = m.store.create_request(chat_id=chat, sender=sender, sender_name="Robin", mode="telegram", subject="",
                               original_message=f"{summary} {n}", summary=summary, scopes=["web"], prompt=f"p{n}",
                               state=state, task_id=task["id"])
    if status:
        m.store.set_state(r.id, state, status=status)
    return m.store.get_request(r.id)


def paused(sid="s-1", kind="destructive"):
    return {"deferred": {"id": "t1", "kind": kind, "name": "mcp__host__mac_shell", "input": {}, "session_id": sid}}


def words(sent):
    return [t for _, t, *_ in sent]


async def say(m, text, cap=5.0):
    s = owner_session(m)
    await s.handle_inbound(text, "telegram", dict(s.reply_meta))
    await until_quiet(cap)


# --- stop ---------------------------------------------------------------------------------------------------------

def test_a_stop_ends_every_run_of_the_task_and_its_waiting_cards_in_any_chat(gate):
    m, sent = gate
    t, other = m.store.create_task("Lease letter"), m.store.create_task("Boiler quote")
    here = work(m, t)
    in_group = work(m, t, chat=GROUP)
    held = work(m, t, chat=GROUP, state="pending", **paused())
    draft = work(m, t, state="pending", held_message={"for_request": here.id, "text": "x"})
    unrelated = work(m, other, chat=GROUP, summary="Get the boiler quote")
    unrelated_card = work(m, other, chat=GROUP, state="pending", summary="Get the boiler quote", **paused())
    asyncio.run(say(m, "stop"))
    for r in (here, in_group, held, draft):
        assert m.store.request_cancelled(r.id) and runguard.is_cancelled(r.id), r.id
    assert m.store.get_request(unrelated.id).state == "running" and not runguard.is_cancelled(unrelated.id)
    assert m.store.get_request(unrelated_card.id).state == "pending"
    assert sorted(m.settled) == [(held.id, "Stopped."), (draft.id, "Stopped.")]
    assert words(sent) == ["Stopped: draft the lease letter. Nothing had been sent."]     # one line, once


def test_a_stop_does_not_call_a_message_to_himself_sent(gate):
    m, sent = gate
    r = work(m, m.store.create_task("Lease letter"))
    from inkbox_claude.gate import destination      # the group is one he said yes to: any other is held for him first
    destination.by_yes(m, r, {"who": "Tenants", "target": GROUP, "mode": "telegram", "meta": {}})

    async def go():
        token = runguard.bind(r.id)
        try:
            await m.send(TG, "Working on it.", "telegram", {"telegram_chat_id": OWNER_TG})
            await m.send(GROUP, "Hello all", "telegram", {"telegram_chat_id": "-100200300", "group_title": "Tenants",
                                                          "conversation_kind": "group"})
        finally:
            runguard.unbind(token)
        sent.clear()
        await say(m, "stop")
    asyncio.run(go())
    assert words(sent) == ["Stopped: draft the lease letter. Already sent before the stop: Telegram to Tenants."]


def test_runs_of_different_tasks_are_still_asked_about(gate, monkeypatch):
    m, sent = gate
    monkeypatch.setenv("GATE_MAX_PARALLEL_RUNS", "4")
    a = work(m, m.store.create_task("Lease letter"))
    b = work(m, m.store.create_task("Boiler quote"), summary="Get the boiler quote")
    s = owner_session(m)
    assert s._running_to_stop(None) is None                                # neither is picked for him
    assert m.store.get_request(a.id).state == m.store.get_request(b.id).state == "running"
    c = work(m, {"id": m.store.task_id_for_request(b.id)}, summary="Get the boiler quote")
    m.store.set_state(a.id, "done")
    assert s._running_to_stop(None).id == c.id                             # two of one task are one piece of work


def test_a_stop_by_number_stops_that_one_only(gate):
    m, _ = gate
    t = m.store.create_task("Lease letter")
    a, b = work(m, t), work(m, t, chat=GROUP)
    asyncio.run(say(m, f"stop #{a.id}"))
    assert m.store.request_cancelled(a.id) and m.store.get_request(b.id).state == "running"


def test_a_schedules_own_run_is_left_to_its_schedule(gate):
    m, _ = gate
    t = m.store.create_task("Lease letter")
    r = work(m, t)
    s = work(m, t, chat=GROUP)
    m.store._db.execute("UPDATE requests SET schedule_id=9 WHERE id=?", (s.id,))
    m.store._db.commit()
    asyncio.run(m.stop_work(r))
    assert not m.store.request_cancelled(s.id)


def test_the_line_names_the_work():
    assert wording.stopped_work_line("Draft the lease letter", []) == "Stopped: draft the lease letter. Nothing had been sent."
    assert wording.stopped_work_line("@the_bot draft the lease letter.", []) == "Stopped: draft the lease letter. Nothing had been sent."
    assert wording.stopped_work_line("PDF export", []) == "Stopped: PDF export. Nothing had been sent."
    assert wording.stopped_work_line("", []) == "Stopped. Nothing had been sent."


# --- join ---------------------------------------------------------------------------------------------------------

def about(task, **kw):
    return decision(wants="work", refers_to={"ref": f"T{task['id']}", "what": "the lease letter"}, name="Update the lease letter",
                    context="Take the last two messages into account.", **kw)


def on_his_list(m, task):
    """The task shows among those his own chat touched lately (convrecord)."""
    mid = m.store.add_message("owner", "inbound", "the lease letter", "telegram")
    s = owner_session(m)
    s.inbound_id = mid
    s._ensure_inbound_on_task(m.store.get_task(task["id"]), "the lease letter")


def test_a_message_about_running_work_goes_into_it(gate, monkeypatch, model):   # noqa: F811
    m, sent = gate
    switch(monkeypatch, "on")
    t = m.store.create_task("Lease letter")
    on_his_list(m, t)
    r = work(m, t, chat=GROUP)
    model["answer"] = about(t)
    asyncio.run(say(m, "take the agent's last two messages about the lease letter into account"))
    assert [x.id for x in m.store.requests_for_task(t["id"])] == [r.id]          # nothing second was started
    assert m.executor.steers[0][0] == r.id and "last two messages" in m.executor.steers[0][1]
    assert words(sent) == [wording.STEER_ACK]
    assert "its work is running now" in model["calls"][0]


def test_a_message_about_work_waiting_on_a_card_is_given_to_it_when_it_runs_again(gate, monkeypatch, model):   # noqa: F811
    m, sent = gate
    switch(monkeypatch, "on")
    t = m.store.create_task("Lease letter")
    on_his_list(m, t)
    r = work(m, t, chat=GROUP, state="pending", **paused())
    model["answer"] = about(t)
    asyncio.run(say(m, "take the agent's last two messages about the lease letter into account"))
    assert [x.id for x in m.store.requests_for_task(t["id"])] == [r.id]
    kept = m.store.get_request(r.id)
    assert kept.state == "pending" and "last two messages" in kept.status[m.JOINED][0]
    assert "its work waits for his answer" in model["calls"][0]
    given = []
    m.executor.give_at_open = lambda rid, text: given.append((rid, text))
    m._give_joined_words(r.id)
    m._give_joined_words(r.id)                                                   # once
    assert len(given) == 1 and given[0][0] == r.id and "last two messages" in given[0][1]


@pytest.mark.parametrize("state", ["running", "pending"])
@pytest.mark.parametrize("named", ["R", "T", "S"])
@pytest.mark.parametrize("wants", ["change_running", "stop_running", "work"])
def test_work_asked_for_in_a_group_is_known_in_his_own_chat(gate, monkeypatch, model, state, named, wants):   # noqa: F811
    """His own chat never touched the task: the record still lists the run, and the number of the run, of its task or
    of a message about it all mean it (2026-12-23: the reading named the message, and a second run was started)."""
    m, sent = gate
    switch(monkeypatch, "on")
    t = m.store.create_task("Lease letter")
    r = work(m, t, chat=GROUP, state=state, **(paused() if state == "pending" else {}))
    from inkbox_claude.gate import convrecord
    built = convrecord.build

    def build(*a, **kw):
        rec = built(*a, **kw)
        rec.background.append(convrecord.Item(at=rec.now, ref="S77", who="you", kind="message to someone", here=False,
                                              text="On it.", request_id=r.id))
        return rec
    monkeypatch.setattr(convrecord, "build", build)
    ref = {"R": f"R{r.id}", "T": f"T{t['id']}", "S": "S77"}[named]
    model["answer"] = decision(wants=wants, refers_to={"ref": ref, "what": "the lease letter"}, name="Update the lease letter")
    asyncio.run(say(m, "no more of the lease letter please" if wants == "stop_running" else "use the agent's last two messages"))
    assert f"R{r.id} · Draft the lease letter" in model["calls"][0]
    assert [x.id for x in m.store.requests_for_task(t["id"])] == [r.id]
    if wants == "stop_running":
        assert m.store.request_cancelled(r.id) and words(sent) == ["Stopped: draft the lease letter. Nothing had been sent."]
    else:
        assert words(sent) == [wording.STEER_ACK]
        kept = m.store.get_request(r.id)
        given = kept.status[m.JOINED][0] if state == "pending" else m.executor.steers[0][1]
        assert "last two messages" in given


@pytest.mark.parametrize("letter", ["Q", "R"])
def test_an_answer_names_its_question_by_either_number(gate, letter):
    from inkbox_claude.gate import convrecord, understand
    m, _ = gate
    q = work(m, m.store.create_task("Lease letter"), state="pending", ask={"question": "Which one?", "kind": "input", "options": []},
             deferred={"id": "a", "kind": "ask", "name": "ask", "input": {"question": "Which one?"}, "session_id": "s"})
    s = owner_session(m)
    rec = convrecord.Record(now=9e9, surface="Telegram", message="the second")
    rec.open_asks = [{"request_id": q.id}]
    for wants in ("answer_open_ask", "change_running"):
        v = understand.guard(s, understand.Call(decision=decision(wants=wants, refers_to={"ref": f"{letter}{q.id}"})), rec, "the second")
        assert v.ok and v.target == q.id


@pytest.mark.parametrize("letter", ["Q", "R"])
def test_words_about_the_work_behind_a_held_command_go_to_the_work(gate, monkeypatch, model, letter):   # noqa: F811
    m, sent = gate
    switch(monkeypatch, "on")
    t = m.store.create_task("Lease letter")
    r = work(m, t, state="pending", **paused())
    model["answer"] = decision(wants="change_running", refers_to={"ref": f"{letter}{r.id}"}, name="Update the lease letter")
    asyncio.run(say(m, "use the agent's last two messages"))
    kept = m.store.get_request(r.id)
    assert kept.state == "pending" and "last two messages" in kept.status[m.JOINED][0]
    assert [x.id for x in m.store.requests_for_task(t["id"])] == [r.id] and words(sent) == [wording.STEER_ACK]


def test_a_group_is_never_shown_his_work_from_elsewhere(gate):
    from inkbox_claude.gate import convrecord
    m, _ = gate
    work(m, m.store.create_task("Lease letter"))
    work(m, m.store.create_task("Boiler quote"), chat=GROUP, sender="telegram:555")
    s = owner_session(m)
    for group, expected in ((True, 0), (False, 1)):
        s.in_group = lambda group=group: group
        rec = convrecord.Record(now=9e9, surface="Telegram", message="hi")
        convrecord._running(rec, m.store, ["tg:1"], s)
        assert len(rec.running) == expected


def test_another_piece_of_work_on_the_same_task_runs_beside_it(gate, monkeypatch, model):   # noqa: F811
    m, _ = gate
    switch(monkeypatch, "on")
    t = m.store.create_task("Lease letter")
    on_his_list(m, t)
    r = work(m, t, chat=GROUP)
    model["answer"] = about(t, separate=True)
    asyncio.run(say(m, "separately, what did the last tenant pay?", cap=0.3))      # the run beside it stays under way
    assert len(m.store.requests_for_task(t["id"])) == 2 and getattr(m.executor, "steers", []) == []
    assert m.store.get_request(r.id).state == "running"


def test_someone_elses_or_finished_work_is_never_joined(gate):
    m, _ = gate
    t = m.store.create_task("Lease letter")
    s = owner_session(m)
    work(m, t, chat=GROUP, sender="telegram:555")
    work(m, t, state="done")
    work(m, t, state="pending", confirm={"tool": "x"})           # a card with no paused run behind it
    assert m.live_work_of(t["id"], s._owners_request) is None


def test_words_given_at_opening_survive_the_pause_that_closed_the_input():
    from inkbox_claude.gate.executor import Executor
    e = Executor.__new__(Executor)
    e._steers, e._steers_closed, e._held = {}, {7}, {}
    assert e.hold_steer(7, "x") is False
    e.give_at_open(7, "his words")
    assert e._held == {7: ["his words"]}

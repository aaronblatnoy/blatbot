"""The one understanding step for the owner's own messages (gate/understand.py): off changes nothing, shadow only
logs, on acts on one decision and checks it first; a decision the guards refuse goes to the older chain.

The model is never called: understand.ask_model is replaced by a fixed answer. Every name and message is invented
(an owner, Robin; a work contact, Sam Ortiz, reached through the Cobalt mailbox of the fixture registry). No network.
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude.gate import understand
from inkbox_claude.gate.router import RouterOutput

from test_convrecord import TG, his_message, owner_session
from test_sent_context import OWNER_TG, make_manager, sent_row


def decision(**kw):
    out = {"refers_to": {"ref": "", "what": ""}, "people": [], "wants": "work", "workstream": "", "place": "",
           "reads": [], "writes": [], "name": "", "context": "", "reply": "", "assumed": "", "ack": "",
           "ask": None, "answer": ""}
    out.update(kw)
    return out


@pytest.fixture
def model(monkeypatch):
    """The model's answer, set per test; every call is kept."""
    box = {"answer": decision(), "calls": []}

    async def fake(system, user, model_name):
        user = user if isinstance(user, str) else await user
        box["calls"].append(user)
        box.setdefault("systems", []).append(system)
        a = box["answer"]
        return (a if isinstance(a, str) else json.dumps(a)), 0.01
    monkeypatch.setattr(understand, "ask_model", fake)
    seen = []
    monkeypatch.setattr(understand, "observers", [seen.append])
    box["seen"] = seen
    return box


def switch(monkeypatch, value):
    monkeypatch.setenv(understand.KNOB, value)


async def settle(m, n=200):
    for _ in range(n):
        await asyncio.sleep(0.01)
        if m.executor.ran:
            return


def test_off_reads_nothing_and_the_chain_runs(tmp_path, monkeypatch, model):
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "off")
    m.router.next = RouterOutput(reply="Hello.", request=None)
    s = owner_session(m)
    asyncio.run(s.handle_inbound("hello there", "telegram", dict(s.reply_meta)))
    assert model["calls"] == [] and model["seen"] == []
    assert any(t == "Hello." for _, t, *_ in sent)


def test_on_starts_the_work_it_decided_with_its_reads_name_and_brief(tmp_path, monkeypatch, model):
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "on")
    his_message(m, "draft a response for sam. happy to help!", ago=30)
    sent_row(m, "owner", TG, "Which email should I answer?", ago=20)
    model["answer"] = decision(
        refers_to={"ref": "", "what": "Sam Ortiz's latest email"},
        people=[{"name": "Sam Ortiz", "who": "a work contact", "workstream": "Cobalt",
                 "reached_via": "the Cobalt mailbox"}],
        wants="work", workstream="Cobalt", place="the Cobalt mailbox", reads=["cobalt_google_read", "not_a_scope"],
        writes=[], name="Read Sam Ortiz's latest email", context="Open the newest email from Sam Ortiz.",
        ack="Reading Sam's latest email.")

    async def go():
        s = owner_session(m)
        await s.handle_inbound("read his most recent email.", "telegram", dict(s.reply_meta))
        await settle(m)
    asyncio.run(go())
    assert m.executor.ran, [t for _, t, *_ in sent]
    req = m.store.get_request(m.executor.ran[0])
    assert req.summary == "Read Sam Ortiz's latest email"
    assert req.scopes == ["cobalt_google_read"]                        # an unknown scope never reaches a request
    assert "WHAT HIS MESSAGE MEANS" in req.prompt and "Sam Ortiz: a work contact" in req.prompt
    assert "read his most recent email." in req.prompt
    # the model read the conversation, oldest first, with the new message on its own; what never changes is in the
    # system prompt (cached from one message to the next), the record in the message
    assert "=== HIS STANDING PREFERENCES ===" in model["systems"][0] and "cobalt_google_read" in model["systems"][0]
    user = model["calls"][0]
    assert user.index("draft a response for sam") < user.index("Which email should I answer?") < user.index(
        "=== HIS NEW MESSAGE")
    assert not any("Which" in t for _, t, *_ in sent[1:])               # nothing asked back
    ev = model["seen"][-1]
    assert ev["action"].startswith("started #") and ev["guard"]["dropped"] == ["not_a_scope"]


def test_a_read_ask_never_carries_a_write_and_a_question_is_never_a_name(tmp_path, monkeypatch, model):
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    from inkbox_claude.gate import convrecord
    rec = convrecord.build(s, "what came in today?")
    call = understand.Call(decision=decision(wants="answer", reads=["cobalt_google_read"],
                                             writes=["cobalt_google_write"]))
    v = understand.guard(s, call, rec, "what came in today?")
    assert v.ok and v.reads == ["cobalt_google_read"] and v.writes == [] and "cobalt_google_write" in v.dropped
    call = understand.Call(decision=decision(wants="work", reads=["web"], name="What should I work on?"))
    assert not understand.guard(s, call, rec, "what should i work on?").ok
    call = understand.Call(decision=decision(wants="work", reads=["web"], name="Rundown of what is due"))
    assert understand.guard(s, call, rec, "what should i work on?").name == "Rundown of what is due"
    his_message(m, "the courier totals for last week", ago=60)
    rec = convrecord.build(s, "again")
    call = understand.Call(decision=decision(wants="work", reads=["web"], name="The courier totals for last week"))
    assert not understand.guard(s, call, rec, "again").ok                 # never an older message of his
    call = understand.Call(decision=decision(wants="work", reads=["web"], name="Merge and deploy"))
    assert understand.guard(s, call, rec, "merge and deploy").name == "Merge and deploy"


@pytest.mark.parametrize("d,why", [
    (decision(wants="setting"), "setting"),
    (decision(wants="something else"), "unknown want"),
    (decision(wants="answer_open_ask", refers_to={"ref": "Q999"}), "no open ask"),
    (decision(wants="change_running", refers_to={"ref": "R999"}), "no running request"),
    (decision(wants="work", name="Book the hall", ask={"question": "Which hall do you want?", "choices": []}),
     "without its choices"),
])
def test_the_guards_send_what_they_refuse_to_the_chain(tmp_path, d, why):
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    from inkbox_claude.gate import convrecord
    v = understand.guard(s, understand.Call(decision=d), convrecord.build(s, "x"), "x")
    assert not v.ok and why in v.why


def test_a_scope_that_needs_his_own_words_comes_only_when_he_names_it(tmp_path):
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    from inkbox_claude.gate import convrecord
    from inkbox_claude.gate.scopes import NO_AUTOMATIC_SCOPES
    assert "telegram_write" in NO_AUTOMATIC_SCOPES
    d = decision(wants="work", name="Post the note", writes=["telegram_write"])
    v = understand.guard(s, understand.Call(decision=d), convrecord.build(s, "post it"), "post it")
    assert v.ok and "telegram_write" not in v.writes and "telegram_write" in v.dropped


def test_a_refused_decision_leaves_the_message_to_the_chain(tmp_path, monkeypatch, model):
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "on")
    model["answer"] = decision(wants="setting")
    m.router.next = RouterOutput(reply="Chain answer.", request=None)
    s = owner_session(m)
    asyncio.run(s.handle_inbound("turn off the reminders", "telegram", dict(s.reply_meta)))
    assert any(t == "Chain answer." for _, t, *_ in sent)
    assert model["seen"][-1]["action"].startswith("fallback: a setting")


def test_an_unreadable_answer_leaves_the_message_to_the_chain(tmp_path, monkeypatch, model):
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "on")
    model["answer"] = "I think he wants a summary."
    m.router.next = RouterOutput(reply="Chain answer.", request=None)
    s = owner_session(m)
    asyncio.run(s.handle_inbound("summary please", "telegram", dict(s.reply_meta)))
    assert any(t == "Chain answer." for _, t, *_ in sent)


def test_an_answer_from_the_record_is_sent_and_nothing_runs(tmp_path, monkeypatch, model):
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "on")
    model["answer"] = decision(wants="answer", reply="Yes. It reached the session at 16:05.")
    s = owner_session(m)
    asyncio.run(s.handle_inbound("did the session get my comment?", "telegram", dict(s.reply_meta)))
    assert any(t == "Yes. It reached the session at 16:05." for _, t, *_ in sent)
    assert m.executor.ran == [] and m.store.recent_requests() == []


def test_his_answer_to_an_open_question_resumes_that_run_with_the_reads_it_names(tmp_path, monkeypatch, model):
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "on")
    task = m.store.create_task("reply to Sam")
    req = m.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Robin", mode="telegram",
                                 subject="", original_message="draft a reply to sam", summary="Reply to Sam",
                                 scopes=["web"], prompt="p", state="pending", task_id=task["id"])
    m.store.set_state(req.id, "pending", status={
        "deferred": {"kind": "ask", "id": "d1", "input": {"question": "Can you paste Sam's email here?"}},
        "ask": {"question": "Can you paste Sam's email here?", "options": []}})
    calls = []

    async def decide_request(rid, word, **kw):
        calls.append((rid, word, kw.get("note")))
        return {"ok": True}
    monkeypatch.setattr(m, "decide_request", decide_request)
    model["answer"] = decision(wants="answer_open_ask", refers_to={"ref": f"Q{req.id}"},
                               reads=["cobalt_google_read"], answer="You can read it yourself in the Cobalt mailbox.")
    s = owner_session(m)
    asyncio.run(s.handle_inbound("no, you should have access.", "telegram", dict(s.reply_meta)))
    assert calls == [(req.id, "answer", "You can read it yourself in the Cobalt mailbox.")]
    assert "cobalt_google_read" in m.store.get_request(req.id).scopes


def test_ask_first_posts_one_question_with_its_choices_and_runs_nothing(tmp_path, monkeypatch, model):
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "on")
    model["answer"] = decision(wants="work", name="Book the hall", reads=["web"],
                               ask={"question": "Which hall should I book for Friday?", "choices": ["East", "North"]})
    s = owner_session(m)
    asyncio.run(s.handle_inbound("book the hall", "telegram", dict(s.reply_meta)))
    req = m.store.recent_requests()[0]
    assert req.state == "pending" and (req.status or {}).get("ask", {}).get("options") == ["East", "North"]
    assert m.executor.ran == []
    assert any("Which hall should I book for Friday?" in t for _, t, *_ in sent)


def test_shadow_decides_beside_the_chain_and_never_acts(tmp_path, monkeypatch, model):
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "shadow")
    monkeypatch.setattr(understand, "_shadow_path", lambda: str(tmp_path / "understand" / "shadow.jsonl"))
    model["answer"] = decision(wants="answer", reply="From the step.")
    m.router.next = RouterOutput(reply="From the chain.", request=None)

    async def go():
        s = owner_session(m)
        await s.handle_inbound("hello", "telegram", dict(s.reply_meta))
        for _ in range(100):
            await asyncio.sleep(0.01)
            if model["seen"]:
                break
    asyncio.run(go())
    said = [t for _, t, *_ in sent]
    assert "From the chain." in said and "From the step." not in said
    assert model["seen"][-1]["mode"] == "shadow" and model["seen"][-1]["action"] == "none (shadow)"
    logged = [json.loads(x) for x in (tmp_path / "understand" / "shadow.jsonl").read_text().splitlines()]
    assert logged[-1]["decision"]["reply"] == "From the step."


def test_fixed_commands_and_other_peoples_messages_keep_their_handlers(tmp_path, monkeypatch, model):
    m, _ = make_manager(tmp_path)
    switch(monkeypatch, "on")
    s = owner_session(m)
    assert understand.protocol(s, "#12 yes") == "a typed handle"
    s.reply_meta["reaction"] = "like"
    assert understand.protocol(s, "x") == "a tapback"
    stranger = m.get("someone@example.org")
    stranger.mode = "email"
    stranger.reply_meta = {"sender": "someone@example.org"}
    assert not understand.eligible(stranger)


def test_the_answer_is_read_from_a_fenced_or_wrapped_object():
    assert understand.parse('```json\n{"wants": "work"}\n```') == {"wants": "work"}
    assert understand.parse('Here it is: {"wants": "nothing"} ') == {"wants": "nothing"}
    assert understand.parse("no object") is None


def test_the_event_keeps_everything_it_entered_with_and_gains_only_the_decision(tmp_path, monkeypatch, model):
    """The decision is added to the inbox event; its origin, chat, reply, attachments, ids and times are untouched."""
    m, _ = make_manager(tmp_path)
    switch(monkeypatch, "on")
    meta = {"sender": f"telegram:{OWNER_TG}", "telegram_user_id": OWNER_TG, "telegram_chat_id": OWNER_TG,
            "conversation_kind": "direct", "message_id": "777", "reply_to_message_id": "",
            "attachments": [{"path": "/tmp/receipt.jpg", "read": "a receipt"}], "replied_to": {"who": "assistant"}}
    ev = m.store.insert_inbox_event(TG, "telegram", "src-1", "telegram", "what does the receipt say?", meta,
                                    lane="owner")

    def row():
        return dict(m.store._db.execute("SELECT * FROM inbox_events WHERE id=?", (ev,)).fetchone())
    before = row()
    model["answer"] = decision(wants="answer", reply="It is for the courier, 12 dollars.")
    s = owner_session(m)
    asyncio.run(s.handle_inbound("what does the receipt say?", "telegram", {**meta, "_inbox_event_ids": [ev]}))
    after = row()
    assert {k: v for k, v in after.items() if k != "meta_json"} == {k: v for k, v in before.items() if k != "meta_json"}
    got = json.loads(after["meta_json"])
    understood = got.pop("understood")
    assert got == json.loads(before["meta_json"])                      # every field it entered with, exactly
    assert understood["decision"]["wants"] == "answer" and "=== HIS NEW MESSAGE" in understood["record"]


def test_an_answer_that_needs_a_read_or_promises_to_look_is_work(tmp_path, monkeypatch, model):
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "on")
    model["answer"] = decision(wants="answer", reads=["cobalt_google_read"], name="Latest from the Cobalt mailbox",
                               reply="Nothing new yet; I'm checking now and will report back.")

    async def go():
        s = owner_session(m)
        await s.handle_inbound("anything new from the vendor?", "telegram", dict(s.reply_meta))
        await settle(m)
    asyncio.run(go())
    assert m.executor.ran, [t for _, t, *_ in sent]
    assert m.store.get_request(m.executor.ran[0]).scopes == ["cobalt_google_read"]
    assert not any("report back" in t for _, t, *_ in sent)           # no promise without the work behind it


def test_shadow_keeps_its_decision_on_the_event_it_read_even_after_the_chain_moved_on(tmp_path, monkeypatch, model):
    m, _ = make_manager(tmp_path)
    switch(monkeypatch, "shadow")
    monkeypatch.setattr(understand, "_shadow_path", lambda: str(tmp_path / "shadow.jsonl"))
    ev = m.store.insert_inbox_event(TG, "telegram", "src-9", "telegram", "hello", {"message_id": "9"}, lane="owner")
    model["answer"] = decision(wants="nothing")
    m.router.next = RouterOutput(reply="Hi.", request=None)

    async def go():
        s = owner_session(m)
        await s.handle_inbound("hello", "telegram", {**s.reply_meta, "_inbox_event_ids": [ev]})
        s.reply_meta = {"_inbox_event_ids": [999999]}                  # the session has moved on to another event
        for _ in range(100):
            await asyncio.sleep(0.01)
            if model["seen"]:
                break
    asyncio.run(go())
    meta = json.loads(m.store._db.execute("SELECT meta_json FROM inbox_events WHERE id=?", (ev,)).fetchone()["meta_json"])
    assert meta["understood_shadow"]["decision"]["wants"] == "nothing" and meta["message_id"] == "9"
    assert "understood" not in meta

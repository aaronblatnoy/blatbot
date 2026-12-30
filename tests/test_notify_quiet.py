"""What the assistant may text the owner on its own (gate/notify.py).

The rule: an unprompted message reaches him only when it needs his decision (an ask), is the result
of something he asked for, or is a real failure of something he asked for. Goal notices, People
notices, feed heads-ups, expired-ask notices, suggestions and proposed goals, "still working" notes
and how someone else's request went are kept on the Outbox page (status "quiet") unless their switch
is on. A follow-up run cannot set the next follow-up, so one status is never posted again and again
(2026-12-09). A real manager on a throwaway store; the channel is a recording
stub, so nothing is sent anywhere. Fictional ids only."""
from __future__ import annotations

import pytest

from inkbox_claude.gate import goals, hosttools, notify, outcomes, settings, suggestions
from inkbox_claude.gate.manager import OWNER_THREAD
from tests.test_owner_channel import TG, build, pending_request

SWITCHES = [spec[0] for spec in notify.TOPICS.values()] + [notify.ALL]


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    for name in SWITCHES:
        monkeypatch.delenv(name, raising=False)
    settings.invalidate()
    yield
    settings.bind(None)
    settings.invalidate()


def quiet_rows(m):
    return [r for r in m.store.console_outbox(200) if r.get("status") == notify.QUIET_STATUS]


# --- the switches ------------------------------------------------------------------------------

def test_every_topic_is_off_by_default_and_has_a_console_switch():
    for topic, (switch, _) in notify.TOPICS.items():
        # Suggestions and proposed goals are asks for his yes, on unless he turns them off (2026-12-14).
        assert notify.allowed(topic) is (topic == "suggestions"), topic
        assert settings.known(switch), switch
    assert notify.allowed("") is True          # no topic: asks, replies, results


def test_a_topic_switch_or_the_all_switch_turns_it_back_on(monkeypatch):
    monkeypatch.setenv("NOTIFY_PEOPLE", "1")
    settings.invalidate()
    assert notify.allowed("people") and not notify.allowed("goals")
    monkeypatch.setenv("NOTIFY_ALL", "1")
    settings.invalidate()
    assert all(notify.allowed(t) for t in notify.TOPICS)


# --- the one place that decides ------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("topic", sorted(notify.TOPICS))
async def test_a_quiet_topic_is_kept_not_sent(tmp_path, monkeypatch, topic):
    monkeypatch.setenv(notify.switch(topic), "0")          # its switch off (suggestions' is on by default)
    settings.invalidate()
    m, channel = build(tmp_path, monkeypatch)
    await m.send_to_approver(f"something about {topic}", kind="notice", topic=topic)
    assert channel.sent == []
    rows = quiet_rows(m)
    assert len(rows) == 1 and rows[0]["target"] == f"quiet:{topic}"
    # The dispatcher only ever picks up queued rows.
    assert all(r.get("status") != "queued" for r in m.store.console_outbox(200))


@pytest.mark.asyncio
async def test_a_quiet_topic_with_its_switch_on_is_sent(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTIFY_GOALS", "1")
    m, channel = build(tmp_path, monkeypatch)
    await m.send_to_approver("I'm keeping this as a goal: the site stays up", kind="proactive",
                             unprompted=True, topic="goals")
    assert quiet_rows(m) == []
    assert any(r["target"] == TG for r in m.store.console_outbox(200))


@pytest.mark.asyncio
async def test_an_ask_card_and_a_plain_reply_are_never_touched(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    req = pending_request(m)
    await m.send_to_approver("Send the notes to the team?", kind="approval", ask=req.id)
    await m.send_to_approver("Done. The notes are in your drafts.")
    sent = [r for r in m.store.console_outbox(200) if r.get("status") != notify.QUIET_STATUS]
    assert len(sent) == 2 and quiet_rows(m) == []


# --- the callers ---------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_goal_notices_are_quiet(tmp_path, monkeypatch):
    monkeypatch.setenv("GOAL_NOTICE_BATCH_S", "0")
    settings.invalidate()
    m, channel = build(tmp_path, monkeypatch)
    await goals.tell(m, "The rules library stays current", adopted=True)
    rows = quiet_rows(m)
    assert len(rows) == 1 and rows[0]["target"] == "quiet:goals"
    assert not any(r["target"] in (TG,) for r in m.store.console_outbox(200))


@pytest.mark.asyncio
async def test_people_notices_are_quiet_and_still_marked_told(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    sent = []

    async def spy(text, **kw):
        sent.append(kw.get("topic"))
    monkeypatch.setattr(m, "send_to_approver", spy)
    person = {"id": 1}
    monkeypatch.setattr(m.store, "people_to_announce", lambda: [(person, None)])
    told = []
    monkeypatch.setattr(m.store, "mark_person_told", lambda pid, p: told.append(pid))
    from inkbox_claude.gate import peopleindex
    monkeypatch.setattr(peopleindex, "notice_line", lambda p, t: "Added: Sam Example")
    await m.flush_people_notices()
    assert sent == ["people"] and told == [1]


@pytest.mark.asyncio
async def test_suggestions_are_made_but_kept_quiet(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTIFY_SUGGESTIONS", "0")          # their switch turned off
    settings.invalidate()
    m, channel = build(tmp_path, monkeypatch)
    item = {"text": "Post the weekly update", "task": "Post the weekly update on the team board", "why": "it is Friday",
            "refs": [], "kind": "other", "writes": ["post"]}
    assert suggestions._ensure(m.store)
    sent = await suggestions._deliver(m, "test-slot", [item])
    assert len(sent) == 1                          # recorded as a suggestion, answerable on the console
    rows = quiet_rows(m)
    assert len(rows) == 1 and rows[0]["target"] == "quiet:suggestions"
    assert not any(r["target"] == TG for r in m.store.console_outbox(200))


@pytest.mark.asyncio
async def test_a_feed_heads_up_is_kept_and_the_run_told_to_stop(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    monkeypatch.setattr(outcomes, "enabled", lambda: True)
    tid = m.store.create_task("Feed updates", [])["id"]
    req = m.store.create_request(chat_id=OWNER_THREAD, sender="Robin", sender_name="Robin", mode="imessage",
                                 subject="", original_message="news", summary="Feed: mail", scopes=[],
                                 prompt="news", state="approved", task_id=tid)
    m.store.set_state(req.id, "approved", status={"feed_source": "mail"})
    req = m.store.get_request(req.id)
    log = {}
    out = await outcomes.send_message({"text": "Heads up: a newsletter arrived."}, m, req, log)
    assert "Nothing was sent" in out and log.get("quiet")
    rows = quiet_rows(m)
    assert len(rows) == 1 and rows[0]["target"] == "quiet:feeds"
    assert not any(r.get("status") in ("queued", "sent", "sending") for r in m.store.console_outbox(200))


@pytest.mark.asyncio
async def test_expired_ask_notice_is_quiet(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    req = pending_request(m)
    monkeypatch.setattr(m.store, "expire_older_than", lambda s: [m.store.get_request(req.id)])
    await m._expire_pending()
    assert [r["target"] for r in quiet_rows(m)] == ["quiet:expired"]


# --- the follow-up chain ---------------------------------------------------------------------------

def test_a_follow_up_run_cannot_set_the_next_follow_up(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_FOLLOWUPS", "1")
    settings.invalidate()
    m, channel = build(tmp_path, monkeypatch)
    tid = m.store.create_task("Deploy", [])["id"]
    first = m.store.create_request(chat_id="tg:-100777", sender="telegram:1", sender_name="Sam", mode="telegram",
                                   subject="", original_message="ship it", summary="ship it", scopes=["host_read"],
                                   prompt="p", state="running", task_id=tid)
    out = hosttools.set_followup({"note": "check the deploy", "in_minutes": 30}, m, first)
    assert out.startswith("Follow-up #"), out
    check = m.store.create_request(chat_id="tg:-100777", sender="telegram:1", sender_name="Sam", mode="telegram",
                                   subject="", original_message="check", summary="Follow-up: check the deploy",
                                   scopes=["host_read"], prompt="p", state="approved", task_id=tid)
    m.store.set_state(check.id, "approved", status={"followup_id": 1})
    out = hosttools.set_followup({"note": "check the deploy again", "in_minutes": 30}, m, m.store.get_request(check.id))
    assert "cannot set another follow-up" in out
    pending = [r for r in m.store.console_followups(50) if r.get("status") == "pending"]
    assert len(pending) == 1

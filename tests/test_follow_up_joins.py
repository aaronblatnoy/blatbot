"""A message that belongs to a request other than its sender's own running run (manager:
GateSession._follow_up_on_open_requests).

The case it comes from, with made-up people: in a group, a colleague asked the assistant to research
someone; her ask needed the owner's yes, so it waited and he got a card. Twelve seconds later she
wrote a hint for the same task. The hint was read as a new request, ran and answered in the group,
and his card still asked whether to do that work. Now the hint joins the waiting ask: one request,
one card, laid out again in place. And who may change whose work:
  1. a person's follow-up on their own waiting ask joins it (30 minutes, at most 3);
  2. the owner's message about someone else's request: steers a running one, answers a waiting one;
  3. someone else's message about the owner's work: a card to him with Apply and Skip;
  4. a message about a third person's request: a new request, as before.
"""
import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import manager as gm, taskpick
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from test_parallel_runs import Picker, wait_for
from tests.quiet import until_quiet

OWNER_TG = "6755550195"
GROUP = "-100"
DANA, OMAR = "4242", "5151"
ASK = "does Lee Marsh at Finch Partners have a fintech background. please do research and report back to us"
HINT = "You'll be able to find him on linkedin"


class JudgePicker(Picker):
    """The steer judgment's stand-in: returns what the test sets, records what it was shown."""

    def __init__(self):
        super().__init__()
        self.verdict = {"choice": "parallel", "steer_id": None, "confidence": 0.9, "probabilities": {}}
        self.steer_calls = []

    async def judge_steer_or_parallel(self, **kw):
        self.steer_calls.append(kw)
        return dict(self.verdict)

    def belongs_to(self, rid, **extra):
        self.verdict = {"choice": f"R{rid}", "steer_id": rid, "confidence": 0.9, "probabilities": {}, **extra}

    def own_ask(self, **extra):
        self.verdict = {"choice": "parallel", "steer_id": None, "confidence": 0.9, "probabilities": {}, **extra}


class Runner:
    def __init__(self):
        self.ran = []
        self.steers = []
        self.ok = True
        self.gate = None

    async def run(self, req, **kw):
        self.ran.append(req)
        if self.gate is not None:
            await self.gate.wait()
        return {"ok": self.ok, "summary": "He led payments at a lender for six years.",
                "error": "" if self.ok else "nothing found", "raw": "result", "tool_calls": ["WebSearch"]}

    def steer(self, rid, text):
        self.steers.append((rid, text))
        return True


class Router:
    """Routes by the message: an ask that needs the owner, or a plain web request."""

    def __init__(self):
        self.calls = []
        self.defer = True

    async def plan_query(self, **kw):
        return None

    async def plain_talk(self, **kw):
        return ""

    async def route(self, **kw):
        self.calls.append(kw)
        if kw.get("action") is False:
            return RouterOutput(reply="He led payments at a lender for six years.")
        words = str(kw.get("message") or "")
        if self.defer:
            return RouterOutput(reply="One moment.", needs_owner=True, owner_action="Research and report back.",
                                request=RouterRequest(prompt=f"Research: {words}", scopes=["web"],
                                                      summary=words[:60]))
        return RouterOutput(reply="Looking.", task_title="Research Lee Marsh",
                            request=RouterRequest(prompt=f"Research: {words}", scopes=["web"],
                                                  summary="Research Lee Marsh"))


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_GROUP_PLAIN_TALK", "0")
    monkeypatch.setenv("GATE_MAX_PARALLEL_RUNS", "4")
    monkeypatch.setattr(gm.graphmem, "enabled", lambda: False)
    sent, edits = [], []
    counter = iter(range(100, 10000))

    async def send_fn(chat_id, text, mode, meta):
        sent.append((chat_id, text, mode, meta))
        if mode == "telegram":
            chat = str(chat_id).removeprefix("tg:")
            return {"message_id": f"tg:{chat}:{next(counter)}"}
        return {}

    async def edit_message(chat_id, message_id, text, buttons=None, **kw):
        edits.append({"chat": str(chat_id), "message": str(message_id), "text": text, "buttons": buttons})

    monkeypatch.setattr(telegram, "edit_message", edit_message)
    monkeypatch.setattr(telegram, "enabled", lambda: True)
    cfg = SimpleNamespace(deepseek_api_key="x", deepseek_model="m", claude_model="sonnet",
                          approver_imessage_conversation_id="conv-owner")
    m = gm.GateSessionManager(cfg=cfg, send_fn=send_fn, mcp_server=None, identity_info={},
                              store_path=str(tmp_path / "gate.db"), exec_cwd=str(tmp_path))
    m.approver_telegram_id = OWNER_TG
    m.store.set_thread(f"tg:{OWNER_TG}", "idle", "telegram", {"telegram_chat_id": OWNER_TG,
                                                             "conversation_kind": "direct"})
    m.router = Router()
    m.executor = Runner()
    m.task_picker = JudgePicker()
    m.router_defines_requests = False
    return SimpleNamespace(m=m, sent=sent, edits=edits)


def meta(user, name, chat=GROUP, title="Harbor Team"):
    return {"sender": f"telegram:{user}", "to": chat, "telegram_chat_id": chat, "telegram_user_id": user,
            "conversation_kind": "group", "group_title": title, "contact": {"name": name}}


async def say(m, text, user=DANA, name="Dana Ruiz", chat=GROUP, title="Harbor Team"):
    await m.get(f"tg:{chat}").handle_inbound(text, "telegram", meta(user, name, chat, title), raise_errors=True)
    await asyncio.sleep(0)


def requests(m):
    with m.store._lock:
        rows = m.store._db.execute("SELECT id FROM requests ORDER BY id").fetchall()
    return [m.store.get_request(int(r["id"])) for r in rows]


def in_group(t, chat=GROUP):
    return [x[1] for x in t.sent if x[0] == f"tg:{chat}"]


def card_rows(t, rid):
    return [x for x in t.sent if x[0] == f"tg:{OWNER_TG}" and (x[3] or {}).get("ask_request_id") == rid]


async def ask_and_wait(t):
    await say(t.m, ASK)
    a, = requests(t.m)
    assert a.state == "pending" and a.status["owner_deferral"]
    assert card_rows(t, a.id), "the owner got a card"
    return a


# ---- 1. the incident ----------------------------------------------------------------------------------------

def test_the_hint_joins_the_waiting_ask_one_request_one_card(setup):
    t = setup
    m = t.m

    async def go():
        a = await ask_and_wait(t)
        cards, group_lines = len(card_rows(t, a.id)), len(in_group(t))
        m.task_picker.belongs_to(a.id)
        await say(m, HINT)
        # One request: the hint is on the ask, in order, with its time; no second run, no second word to her.
        assert [r.id for r in requests(m)] == [a.id]
        fresh = m.store.get_request(a.id)
        assert fresh.state == "pending"
        assert fresh.prompt.index(ASK) < fresh.prompt.index(HINT)
        assert "Follow-up from Dana Ruiz at " in fresh.prompt
        joined, = fresh.status["follow_ups"]
        assert joined["words"] == HINT and joined["at"] > 0 and joined["message_id"]
        assert HINT in fresh.original_message
        assert m.executor.ran == []
        assert len(in_group(t)) == group_lines
        # One card: the one in his chat is laid out again in place, the hint under the ask, buttons kept.
        assert len(card_rows(t, a.id)) == cards
        edit, = t.edits
        assert edit["chat"] == OWNER_TG and edit["buttons"]
        row = m.store.newest_card(a.id)
        assert HINT in json.loads(row["meta_json"]).get("card_more", "") + row["text"]
        # The judgment saw the waiting ask, in her words, as one of the things the hint may belong to.
        shown, = m.task_picker.steer_calls[-1]["runs"]
        assert shown["id"] == a.id and shown["waiting"] and shown["own"] and ASK in shown["asked"]
        assert shown["asked_seconds_ago"] >= 0
        # He taps Answer: the run gets the whole ask, the hint included.
        out = await m.decide_request(a.id, "yes", source="telegram card")
        assert out["ok"]
        await wait_for(lambda: m.executor.ran)
        run, = m.executor.ran
        assert ASK in run.prompt and HINT in run.prompt
    asyncio.run(go())


# ---- 2. what the judgment is shown --------------------------------------------------------------------------

def test_waiting_ask_is_shown_only_to_its_sender_in_its_chat_within_30_minutes(setup):
    t = setup
    m = t.m

    async def go():
        a = await ask_and_wait(t)
        picker = m.task_picker
        await say(m, "what time is the offsite on friday", user=OMAR, name="Omar Pike")
        assert picker.steer_calls == [], "another sender's message is never shown her ask"
        await say(m, HINT, chat="-200", title="Other Room")
        assert picker.steer_calls == [], "the same sender in another chat is never shown it"
        picker.belongs_to(a.id)
        await say(m, HINT)
        assert [r["id"] for r in picker.steer_calls[-1]["runs"]] == [a.id]
        picker.steer_calls.clear()
        with m.store._lock:
            m.store._db.execute("UPDATE requests SET created_at=created_at-1801 WHERE id=?", (a.id,))
            m.store._db.commit()
        await say(m, "his profile says he moved in 2019")
        assert picker.steer_calls == [], "after 30 minutes the waiting ask is no longer shown"
    asyncio.run(go())


def test_the_judgment_is_told_what_a_waiting_ask_is_and_asked_what_it_settles(monkeypatch):
    seen = {}

    class Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            seen.update(json)
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"answers": {
                "route": {"choice": "parallel", "confidence": 0.9, "probabilities": {}},
                "settles": {"choice": "R7", "confidence": 0.9}}})

    monkeypatch.setattr(taskpick.httpx, "AsyncClient", Client)
    waiting = {"id": 7, "asked": ASK, "summary": "Research Lee Marsh", "asked_by": "Dana Ruiz", "started": False,
               "waiting": True, "own": True, "asked_seconds_ago": 300, "seconds_since_last_message": 300,
               "burst_eligible": False, "doing_now": "Waiting for the owner's approval; nothing has been done yet."}
    out = asyncio.run(taskpick.TaskPicker(api_key="k").judge_steer_or_parallel(
        message="is Lee Marsh a fintech person?", sender_label="Dana Ruiz", runs=[waiting], history=[]))
    option = seen["questions"]["route"]["criteria"]["R7"]
    assert "waiting for the owner's approval" in option["state"]
    assert "follow-up to it, not a new request" in option["meaning"]
    assert any("hints at how to do that waiting ask" in line
               for line in seen["questions"]["route"]["instructions"]["how_to_decide"])
    assert set(seen["questions"]["settles"]["criteria"]) == {"R7", "none"}
    assert "owner_answer" not in seen["questions"]
    assert out["steer_id"] is None and out["settles_id"] == 7


# ---- an unrelated message, the limit and the fallback -------------------------------------------------------

def test_an_unrelated_second_message_is_a_new_request_and_the_card_is_left_alone(setup):
    t = setup
    m = t.m

    async def go():
        a = await ask_and_wait(t)
        m.task_picker.own_ask()
        await say(m, "can you also book the boardroom for thursday at 3")
        assert len(requests(m)) == 2
        assert "follow_ups" not in (m.store.get_request(a.id).status or {})
        assert t.edits == []
    asyncio.run(go())


def test_the_fourth_follow_up_is_a_new_request(setup):
    t = setup
    m = t.m

    async def go():
        a = await ask_and_wait(t)
        m.task_picker.belongs_to(a.id)
        for hint in ("his linkedin is public", "he was at a lender before", "check the 2019 press release"):
            await say(m, hint)
        assert len(requests(m)) == 1
        assert len(m.store.get_request(a.id).status["follow_ups"]) == 3
        await say(m, "and his podcast episode too")
        assert len(requests(m)) == 2
        assert len(m.store.get_request(a.id).status["follow_ups"]) == 3
        assert "podcast" not in m.store.get_request(a.id).prompt
    asyncio.run(go())


def test_an_error_while_joining_falls_back_to_a_new_request(setup, monkeypatch):
    t = setup
    m = t.m

    def broken(*a, **kw):
        raise RuntimeError("disk full")

    async def go():
        a = await ask_and_wait(t)
        m.task_picker.belongs_to(a.id)
        monkeypatch.setattr(m.store, "join_waiting_request", broken)
        await say(m, HINT)
        assert len(requests(m)) == 2
        assert "follow_ups" not in (m.store.get_request(a.id).status or {})
    asyncio.run(go())


# ---- 4 (point 4 of the brief): a card whose ask was answered elsewhere closes by itself ----------------------

@pytest.mark.parametrize("ok", [True, False])
def test_a_run_that_answers_the_same_ask_closes_the_waiting_one(setup, ok):
    t = setup
    m = t.m

    async def go():
        a = await ask_and_wait(t)
        m.router.defer = False                 # the same question again, this time a plain web read
        m.executor.ok = ok
        m.task_picker.own_ask(settles_id=a.id)
        await say(m, "is Lee Marsh at Finch Partners a fintech person?")
        b = requests(m)[-1]
        assert b.id != a.id and b.status.get("settles_waiting") == a.id
        await wait_for(lambda: m.store.get_request(b.id).state in ("done", "failed"))
        await until_quiet()
        waiting = m.store.get_request(a.id)
        if ok:
            assert waiting.state == "done" and waiting.status["outcome"] == f"answered by request {b.id}"
            edit = t.edits[-1]
            assert "Answered in Harbor Team." in edit["text"] and not edit["buttons"]
        else:
            assert waiting.state == "pending" and t.edits == []
    asyncio.run(go())


# ---- who may change whose work ------------------------------------------------------------------------------

def owner_meta(chat=GROUP):
    return meta(OWNER_TG, "Robin")


async def owner_says(m, text):
    await m.get(f"tg:{GROUP}").handle_inbound(text, "telegram", owner_meta(), raise_errors=True)
    await asyncio.sleep(0)


def test_rule2_his_message_answers_someone_elses_waiting_ask(setup):
    t = setup
    m = t.m

    async def go():
        a = await ask_and_wait(t)
        m.task_picker.belongs_to(a.id, owner_answer="go")
        await owner_says(m, "yes, and look at his old firm too")
        call = m.task_picker.steer_calls[-1]
        assert call["owner"] is True and [r["id"] for r in call["runs"]] == [a.id]
        assert not call["runs"][0]["own"]
        await wait_for(lambda: m.executor.ran)
        run, = m.executor.ran
        assert "look at his old firm too" in run.prompt
        assert [r.id for r in requests(m)] == [a.id]
        assert "Approved." in t.edits[-1]["text"] and not t.edits[-1]["buttons"]
    asyncio.run(go())


def test_rule2_his_skip_closes_someone_elses_waiting_ask(setup):
    t = setup
    m = t.m

    async def go():
        a = await ask_and_wait(t)
        m.task_picker.belongs_to(a.id, owner_answer="skip")
        await owner_says(m, "leave that one, I'll handle it")
        assert m.store.get_request(a.id).state == "rejected"
        assert m.executor.ran == []
        assert "Skipped." in t.edits[-1]["text"] and not t.edits[-1]["buttons"]
    asyncio.run(go())


def test_rule2_an_unclear_message_of_his_never_approves_the_waiting_ask(setup):
    # His message is read as being about the waiting ask, but not as a clear go or skip: nothing is approved by
    # default. The ask keeps waiting on its card, with its buttons, and nothing runs for it.
    t = setup
    m = t.m

    async def go():
        a = await ask_and_wait(t)
        edits_before = len(t.edits)
        m.task_picker.belongs_to(a.id)                      # no owner_answer in the verdict
        await owner_says(m, "lol what is he even asking")
        assert m.store.get_request(a.id).state == "pending"
        assert (m.store.get_request(a.id).status or {}).get("owner_deferral")
        assert all(a.id != getattr(r, "id", None) for r in m.executor.ran)
        assert all("Approved." not in e["text"] for e in t.edits[edits_before:])
    asyncio.run(go())


def test_his_go_ahead_needs_to_be_clear_and_his_skip_only_likely():
    from inkbox_claude.gate import taskpick
    extras = taskpick.TaskPicker._steer_extras
    assert "owner_answer" not in extras({"owner_answer": {"choice": "go", "confidence": 0.7}}, {})
    assert extras({"owner_answer": {"choice": "go", "confidence": 0.85}}, {})["owner_answer"] == "go"
    assert extras({"owner_answer": {"choice": "skip", "confidence": 0.65}}, {})["owner_answer"] == "skip"
    assert "owner_answer" not in extras({"owner_answer": {"choice": "skip", "confidence": 0.3}}, {})
    assert "owner_answer" not in extras({"owner_answer": {"choice": "maybe", "confidence": 0.99}}, {})


def test_rule2_his_message_steers_someone_elses_running_request(setup):
    t = setup
    m = t.m

    async def go():
        m.router.defer = False
        m.executor.gate = asyncio.Event()
        await say(m, "research Finch Partners' latest fund")
        b, = requests(m)
        await wait_for(lambda: m.executor.ran)
        m.task_picker.belongs_to(b.id)
        await owner_says(m, "focus on their 2026 vintage")
        assert m.executor.steers and m.executor.steers[-1][0] == b.id
        assert "focus on their 2026 vintage" in m.executor.steers[-1][1]
        assert len(requests(m)) == 1
        m.executor.gate.set()
    asyncio.run(go())


def test_rule3_someone_elses_change_to_his_running_work_waits_for_apply(setup):
    t = setup
    m = t.m

    async def go():
        m.executor.gate = asyncio.Event()
        await owner_says(m, "pull the Finch Partners deck numbers")
        mine, = requests(m)
        await wait_for(lambda: m.executor.ran)
        m.task_picker.belongs_to(mine.id)
        await say(m, "use the Q3 numbers instead", user=OMAR, name="Omar Pike")
        assert m.executor.steers == [], "nobody else steers his work by themselves"
        call = m.task_picker.steer_calls[-1]
        assert [r["id"] for r in call["runs"]] == [mine.id] and call["owner"] is False
        prop = requests(m)[-1]
        assert prop.status["change_proposal"]["target"] == mine.id
        card = card_rows(t, prop.id)[-1]
        assert "Omar Pike wants to change" in card[1] and "use the Q3 numbers instead" in card[1]
        assert [b["text"] for b in card[3]["telegram_buttons"][0]] == ["Apply", "Skip"]
        told = [x for x in in_group(t) if "waiting for" in x]
        assert len(told) == 1
        out = await m.decide_request(prop.id, "yes", source="telegram card")
        assert out["ok"]
        assert m.executor.steers[-1][0] == mine.id and "use the Q3 numbers instead" in m.executor.steers[-1][1]
        assert "Applied." in t.edits[-1]["text"]
        m.executor.gate.set()
    asyncio.run(go())


def test_rule3_skip_leaves_his_work_alone_and_apply_after_it_ended_starts_a_follow_up(setup):
    t = setup
    m = t.m

    async def go():
        await owner_says(m, "pull the Finch Partners deck numbers")
        mine, = requests(m)
        await wait_for(lambda: m.store.get_request(mine.id).state == "done")
        # Ended: no longer something to steer, so no proposal is even possible from the chat now.
        m.executor.gate = asyncio.Event()
        await owner_says(m, "and draft the summary table")
        second = requests(m)[-1]
        await wait_for(lambda: len(m.executor.ran) == 2)
        m.task_picker.belongs_to(second.id)
        await say(m, "round to millions", user=OMAR, name="Omar Pike")
        skip = requests(m)[-1]
        assert (await m.decide_request(skip.id, "no", source="telegram card"))["ok"]
        assert m.executor.steers == [] and m.store.get_request(skip.id).state == "rejected"
        await say(m, "and label the axes", user=OMAR, name="Omar Pike")
        prop = requests(m)[-1]
        m.executor.gate.set()
        await wait_for(lambda: m.store.get_request(second.id).state == "done")
        m.executor.gate = None
        assert (await m.decide_request(prop.id, "yes", source="telegram card"))["ok"]
        assert m.store.get_request(prop.id).status["outcome"].startswith("follow-up #")
        await wait_for(lambda: len(m.executor.ran) == 3)
        follow = m.executor.ran[-1]
        assert "label the axes" in follow.prompt and follow.sender == f"telegram:{OWNER_TG}"
    asyncio.run(go())


def test_rule4_a_message_about_a_third_persons_request_is_a_new_request(setup):
    t = setup
    m = t.m

    async def go():
        a = await ask_and_wait(t)
        m.task_picker.belongs_to(a.id)       # even a judgment that says so cannot hand it over
        await say(m, "try his linkedin", user=OMAR, name="Omar Pike")
        assert m.task_picker.steer_calls == []
        assert len(requests(m)) == 2 and "follow_ups" not in (m.store.get_request(a.id).status or {})
    asyncio.run(go())

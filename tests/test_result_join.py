"""One message that asks several things gives one result card, its original whole (gate/resultjoin.py, readycard)."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import asks, cardspec, feeds, notdone, originals, ownergate, prepare, readycard, resultjoin
from tests.arrive_shape import ask, decision
from tests.test_permission_prompt import Sent

SAID = ("need three things from you. 1. look over the garden plan and tell me anything you want changed. 2. put the "
        "watering timer on the shed server, the zip and its notes are right under this, it is one small service. "
        "3. set the two values in the settings page once the timer runs, and tell Dana when they are in so that she "
        "can try the first watering herself before the open day on Sunday.")
KEYS = ["chat:55:9", "chat:55:9#ask-2", "chat:55:9#ask-3"]
WHATS = ["Look over the garden plan", "Put the watering timer on the shed server", "Set the two values in the settings page"]
ITEM = {**feeds.item("55:9", f"Sam Rivera: {SAID}", "2027-01-01T16:37:55+00:00", "Sam Rivera", said=SAID)}


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def s(tmp_path, monkeypatch):
    monkeypatch.setattr(prepare, "CHAT_SOURCES", tuple(prepare.CHAT_SOURCES) + ("chat",))
    monkeypatch.setattr(readycard, "_record_item", lambda *a, **k: None)
    monkeypatch.setattr(readycard, "code_source", lambda req: "Sam Rivera · Telegram · 11:37 AM")
    return Sent(tmp_path, monkeypatch)


def start(s, n, state="running", parts=KEYS, result=True):
    """The run of one of the message's asks, as arrive starts it."""
    p = {"item": dict(ITEM), "task": WHATS[n], "kind": "other", "ask": ask(WHATS[n], "do"),
         "original": originals.chat_original("chat", ITEM),
         "arrive": {"ref": KEYS[n], "direct": True, "origin": {}, "parts": list(parts)}}
    if result:
        p["result"] = {"header": f"The answer on part {n + 1} is ready", "source": "Sam", "plan": ["Read the note", "Checked it"],
                       "result": f"Part {n + 1} is ready.\nBlocked: the shed server is off; switching it on unblocks it."}
    req, _new = s.m.store.create_request_once(chat_id="chat", sender="Sam", sender_name="Sam Rivera", mode="telegram", subject="",
                                   original_message=SAID, summary=WHATS[n], scopes=["web"], prompt="p", state=state, bypass_dedupe=True,
                                   task_id=s.m.store.create_task(WHATS[n])["id"])
    s.m.store.set_state(req.id, state, status={"feed_source": "chat", "prepare": p})
    return s.m.store.get_request(req.id)


def end(s, req):
    return run(readycard.deliver_result(s.m, s.m.store.get_request(req.id), dict(s.m.store.get_request(req.id).status)))


def shown(s):
    return [telegram.visible(t) for t, _ in s.out]


def test_three_runs_of_one_message_give_one_card_with_a_line_for_each(s):
    reqs = [start(s, n) for n in range(3)]
    assert end(s, reqs[2]) and end(s, reqs[0]) and s.out == [], "nothing goes while another of them still runs"
    assert end(s, reqs[1])
    assert len(s.out) == 1, "one message, one card"
    card = shown(s)[0]
    assert card.startswith("What came of the 3 things Sam asked\n")
    assert card.count("Original message") == 1 and SAID in card
    for n, what in enumerate(WHATS):
        label = readycard.ask_label(reqs[n])
        assert what.startswith(label) and f"{label}: Part {n + 1} is ready." in card
    assert card.index("Part 1") < card.index("Part 2") < card.index("Part 3") and "Read the note" not in card
    assert cardspec.validate("result", s.out[0][0], []) == []
    assert all(s.m.store.get_request(r.id).state == "done" for r in reqs)


def test_one_that_could_not_be_done_is_a_line_on_the_same_card(s):
    a, b = start(s, 0), start(s, 1, result=False)
    parts = KEYS[:2]
    for r in (a, b):
        p = s.m.store.get_request(r.id).status["prepare"]
        p["arrive"]["parts"] = parts
        s.m.store.put_status(r.id, "prepare", p)
    end(s, a)
    s.m.store.set_state(b.id, "done", status=s.m.store.get_request(b.id).status)
    assert run(notdone.send(s.m, s.m.store.get_request(b.id), "the shed server is switched off"))
    assert len(s.out) == 1 and "The shed server is switched off." in shown(s)[0] and "Part 1 is ready." in shown(s)[0]


def test_a_message_with_one_ask_is_sent_at_once_as_ever(s):
    req = start(s, 0, parts=[])
    assert end(s, req) and len(s.out) == 1
    assert shown(s)[0].startswith("The answer on part 1 is ready\n")


def test_an_ending_never_waits_for_good(s):
    a, _ = start(s, 0), start(s, 1)
    end(s, a)
    assert run(resultjoin.sweep(s.m)) == 0 and s.out == []
    assert run(resultjoin.sweep(s.m, now=time.time() + resultjoin.WAIT_S + 1)) == 1
    assert len(s.out) == 1 and "Part 1 is ready." in shown(s)[0]
    assert run(resultjoin.sweep(s.m, now=time.time() + resultjoin.WAIT_S + 1)) == 0, "once"


def test_a_card_that_could_not_go_is_tried_again(s, monkeypatch):
    a = start(s, 0, parts=KEYS[:2])
    b = start(s, 1, parts=KEYS[:2])
    real = readycard.send_joined

    async def fail(*a, **kw):
        raise OSError("offline")
    monkeypatch.setattr(readycard, "send_joined", fail)
    end(s, a), end(s, b)
    monkeypatch.setattr(readycard, "send_joined", real)
    assert s.out == [] and run(resultjoin.sweep(s.m, now=time.time() + resultjoin.WAIT_S + 1)) == 1 and len(s.out) == 1


def test_a_request_older_than_the_look_back_is_still_told(s):
    a, b = start(s, 0, parts=KEYS[:2]), start(s, 1, parts=KEYS[:2])
    s.m.store._db.execute("UPDATE requests SET created_at=created_at-?", (5 * 86400,))
    s.m.store._db.commit()
    end(s, a), end(s, b)
    assert len(s.out) == 1


def kept(s, req, **more):
    p = s.m.store.get_request(req.id).status["prepare"]
    p[resultjoin.WAITS] = {"at": time.time() - 9999, "as": resultjoin.RESULT, "why": "", **more}
    s.m.store.put_status(req.id, "prepare", p)


@pytest.mark.parametrize("written", [False, True])
def test_a_restart_in_the_middle_of_sending_loses_nothing_and_says_nothing_twice(s, written):
    """Marked as going, then cut off: made again when its card never reached the outbox, else left to the outbox."""
    a, _ = start(s, 0, state="done", parts=KEYS[:2]), start(s, 1, state="done", parts=KEYS[:2], result=False)
    began = time.time() - resultjoin.GOING_S - 60
    kept(s, a, going=began)
    if written:
        s.m.store.add_outbox("owner", "tg:42", "telegram", "the card", {"ready_result": a.id, "x": 1}, "proactive")
    assert run(resultjoin.sweep(s.m)) == (0 if written else 1) and len(s.out) == (0 if written else 1)
    assert run(resultjoin.sweep(s.m)) == 0 and len(s.out) == (0 if written else 1)


def test_a_delivery_that_was_not_confirmed_is_left_to_the_outbox(s, monkeypatch):
    a, b = start(s, 0, parts=KEYS[:2]), start(s, 1, parts=KEYS[:2])

    async def unsure(target, text, mode, meta):
        raise TimeoutError("the message was queued but its delivery was not confirmed")
    s.m.send_fn = unsure
    monkeypatch.setattr(resultjoin, "_in_outbox", lambda store, req, since: True)
    end(s, a), end(s, b)
    assert all(resultjoin._kept(s.m.store.get_request(r.id)).get("sent") for r in (a, b))


def test_a_notice_that_did_not_go_is_tried_again(s, monkeypatch):
    a = start(s, 0, parts=KEYS[:2], result=False)
    start(s, 1, state="done", parts=KEYS[:2], result=False)
    s.m.store.set_state(a.id, "done", status=s.m.store.get_request(a.id).status)
    real = s.m.send_to_approver

    async def fail(*a, **kw):
        raise OSError("offline")
    s.m.send_to_approver = fail
    assert run(notdone.send(s.m, s.m.store.get_request(a.id), "the shed server is switched off"))
    s.m.send_to_approver = real
    assert s.out == [] and run(resultjoin.sweep(s.m, now=time.time() + resultjoin.WAIT_S + 1)) == 1 and len(s.out) == 1


def test_work_done_again_sends_its_newer_ending_only(s):
    old, new = start(s, 0, state="done", parts=KEYS[:2]), start(s, 0, parts=KEYS[:2])
    start(s, 1, state="done", parts=KEYS[:2], result=False)
    p = s.m.store.get_request(new.id).status["prepare"]
    p["result"]["result"] = "Part 1 is ready, with the change."
    s.m.store.put_status(new.id, "prepare", p)
    kept(s, old)
    assert run(resultjoin.sweep(s.m)) == 1, "the newer run is still going: what has ended goes, once"
    end(s, new)
    assert len(s.out) == 2 and run(resultjoin.sweep(s.m, now=time.time() + 9999)) == 0


def test_every_ask_of_one_message_knows_the_others():
    d = {**decision("55:9", "card", direct=True, todo="bot", kind="other", task=WHATS[0], work=True, doable=True),
         "asks": [ask(w, "do") for w in WHATS] + [ask("Bring the keys", "remind")], "item": dict(ITEM), "ref": KEYS[0], "facts": {}}
    source = prepare.CHAT_SOURCES[0]
    got = asks.expand(source, d)
    work = [p for p in got if p["outcome"] != "remind"]
    assert len(work) == 3 and all(p[asks.PARTS] == [w["ref"] for w in work] for p in work)
    from inkbox_claude.gate import arrive
    assert arrive.mark_of({**work[1], "verdict": {}}, None)["parts"] == [w["ref"] for w in work]


# -- the chat original is whole -----------------------------------------------------------------------------------------------

def test_a_chat_original_is_never_cut_in_the_middle_of_a_sentence():
    assert ITEM["title"].endswith("...") and ITEM["said"] == SAID
    att = originals.chat_original(prepare.CHAT_SOURCES[0], ITEM)
    assert att["messages"][0]["text"] == SAID
    block = telegram.visible(cardspec.original_block(cardspec.original_of(prepare.CHAT_SOURCES[0], ITEM, att)))
    assert SAID in block and "..." not in block


def test_messages_read_together_keep_each_one_whole():
    other = feeds.item("55:10", "Sam Rivera: " + SAID[::-1], "2027-01-01T16:38:55+00:00", "Sam Rivera", said="And bring " + SAID)
    merged = prepare.merge_items(prepare.CHAT_SOURCES[0], dict(ITEM), other)
    assert [m["text"] for m in merged["messages"]] == [SAID, "And bring " + SAID]
    assert SAID in originals.chat_original(prepare.CHAT_SOURCES[0], merged)["text"]


def test_the_feed_readers_hand_over_the_whole_message():
    import inspect
    from inkbox_claude import accountledger
    from inkbox_claude.gate import feedspecs
    for source in (inspect.getsource(feedspecs.telegram), inspect.getsource(accountledger)):
        assert "said=m.get(" in source


# -- a result's own words -----------------------------------------------------------------------------------------------------

def test_a_result_card_is_its_bottom_line_then_labelled_lines_then_a_text_he_needs_whole(s):
    req = start(s, 0, parts=[])
    script = "Hi Dana,\n\n" + "The open day is on Sunday and the garden opens at nine. " * 9
    result = {"header": "Your script for the open day is ready", "source": "Sam", "plan": ["Read the note", "Wrote it"],
              "result": "The script is ready for Sunday.\nDue: Sunday at nine\n\nDana has not seen it yet.", "write_up": script}
    text = readycard.result_text(s.m.store.get_request(req.id), result)
    words = telegram.visible(text)
    assert "Result: The script is ready for Sunday.\nDue: Sunday at nine\n\nAlso: Dana has not seen it yet.\n\nWrite-up\n" in words
    assert words.rstrip().endswith(script.strip()) and "Read the note" not in words
    assert cardspec.validate("result", text, []) == []


def test_a_result_with_a_long_paragraph_is_sent_back_to_the_run():
    from inkbox_claude.gate import hosttools
    assert any("write_up" in p for p in hosttools.result_problems("The garden is ready. " * 30))
    assert hosttools.result_problems("The garden is ready.\nDue: Sunday") == []


def test_the_joined_card_and_the_log_carry_no_internal_key(s):
    reqs = [start(s, n) for n in range(3)]
    for r in reqs:
        end(s, r)
    assert "#ask" not in s.out[0][0] and json.dumps(ownergate.report())

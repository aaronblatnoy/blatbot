"""An email that asks for something gets the thing requested on its card, never only a reply.

The owner, 2026-12-18: "how come it didn't actually do the thing i asked it to do? it should actually take an action,
not just respond to an email." Then, of how it must do it: a prepared run carries out no hard write on its own, not
for anyone, not even a delivery to him himself; it REQUESTS the hard write (the held call, the card's button), and the
write is carried out only on his tap. Of the card: "i do like for there to be some structure with like headings with
what each thing is." And earlier, of a second email about a matter that already had a card: the decision kept it with
"edit that card", a line he never received.

Three incidents, rebuilt with made-up people, mailboxes, sites and files. Nothing is read from a real connection and
nothing is sent anywhere: the channel and the tools are stubs.

A. An email asks for the fall interview files, sent to Sam Lee on iMessage. The run finds them and requests the send:
   nothing is sent, the card's first button is the send with a Will do block naming who, the channel and the files; his
   tap carries out exactly that call once, and the card then says it under Done. Asked for on his own iMessage, the same
   send reaches only him: no card asks him about it, it goes when the run ends (2026-12-24,
   gate/ownchat.py).
B. An email asks for a title change on the club site. The run holds the site's call only; the card still carries the
   reply's Send and Draft (built by code from the stored response), a Will do block from and to, and a reply that says
   the change is being made.
C. A second email on a matter whose card is still pending: the old card is closed as replaced (not declined, not
   waved off) and one new card goes out covering both, never a silent "kept"."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (arrive, askcard, cardspec, mailwork, originals, outcomes, ownerroute, permhook, prepare,
                                readycard, replydraft, sendpress, settings, workround, writekinds)
from inkbox_claude.gate import suggestions as sg
from tests.arrive_shape import Model, answer, decision
from tests.test_arrive import _manager, _recorded
from tests.test_askcard import OWNER_TG, cards, tap_of  # noqa: F401
from tests.test_card_spec import (ACCOUNT, DRAFT, READS, ROW, SEND, SERVER, card, finish, good, labels, mailbox,
                                  original, prepared, work_of)
from tests.test_card_spec import READY as SPEC_READY
from tests.test_card_spec import check as spec_check  # noqa: F401
from tests.test_draft_button import held_reply  # noqa: F401
from tests.test_mail_work_scopes import (NO_WEB, OWNER_ADDR, SITE_READ, SITE_TOOL, SITE_WRITE, held_by_run, m,  # noqa
                                         person, run_tools, start)
from tests.test_prepare import manager  # noqa: F401
from tests.test_referent import owner  # noqa: F401

FILES = ["/tmp/blatbot-test/fall-interviews/interview-notes-1.pdf",
         "/tmp/blatbot-test/fall-interviews/interview-notes-2.pdf"]
NAMES = "interview-notes-1.pdf, interview-notes-2.pdf"
DELIVER = "Send the fall interview files to me on iMessage"
TO_SAM = {"to": "Sam Lee", "surface": "imessage", "text": "The fall interview files you asked for.", "files": list(FILES)}
TO_ME = {"to": "me", "surface": "imessage", "text": "The fall interview files you asked for.", "files": list(FILES)}
READY = {"header": "Fall interview files are ready to send to you",
         "source": "Alex Gray · email · 5:21 PM",
         "plan": ["Read your email asking for the fall interview files", "Found the two interview files in the mailbox",
                  "Prepared the send to your iMessage"],
         "options": ["send"]}
SITE_ARGS = {"id": "bm-7", "position": "Grand Admiral"}
SITE_READY = {"header": "Dana Reyes's title change on the club site is ready",
              "source": "Dana Reyes · email · 5:21 PM",
              "plan": ["Read Dana Reyes's email", "Found her row on the club site", "Prepared the title change"],
              "options": ["save"],
              "changes": [{"what": "Dana Reyes's position on the club site", "from": "Co-President",
                           "to": "Grand Admiral"}]}
DOING = ("Hi Dana,\n\nThanks. Your position on the club site is being changed from Co-President to Grand Admiral "
         "with this reply.\n\nBest,\nAlex")
LOOKING = ("Hi Dana,\n\nThanks. I'll take a look at the title on the website and update it if it checks out.\n\n"
           "Best,\nAlex")


@pytest.fixture
def a(m, monkeypatch, tmp_path):
    """The fixture of the work-scopes tests, with his iMessage on record and the two files the run found."""
    import sys
    here = sys.modules[__name__]
    folder = tmp_path / "fall-interviews"
    folder.mkdir()
    files = []
    for name in NAMES.split(", "):
        (folder / name).write_bytes(b"%PDF-1.4 made-up interview notes")
        files.append(str(folder / name))
    monkeypatch.setattr(here, "FILES", files)
    monkeypatch.setattr(here, "TO_ME", {**TO_ME, "files": list(files)})
    monkeypatch.setattr(here, "TO_SAM", {**TO_SAM, "files": list(files)})
    sam = m.store.create_person(display="Sam Lee", note="the club's recruiting lead")
    m.store.add_contact(sam["id"], "phone", "+15555550123")
    m.approver_conv = "conv-owner-test"
    m.approver_phone = "+15555550100"
    monkeypatch.setattr(ownerroute, "telegram_ready", lambda mgr: True)     # his cards come on Telegram
    monkeypatch.setattr(workround, "allowed_files", lambda paths: list(paths))
    return m


def visible(text):
    return telegram.visible(text)


def deliver_card(m, req):
    """The card as the gateway keeps it once sent: its row, so a tap on it is a tap on the newest card."""
    text, markup = card(m, req)
    meta = {"ask_request_id": req.id, "telegram_buttons": markup, "card_for": f"#{req.id}",
            "card_hash": askcard.card_hash(m.store.get_request(req.id)), "card_asks": cardspec.asks_of(markup, req.id)}
    row = m.store.add_outbox(f"tg:{OWNER_TG}", f"tg:{OWNER_TG}", "telegram", text, meta, "approval")
    m.store.set_outbox_state(row, "sent", provider_message_id=f"tg:{OWNER_TG}:55")
    return text, markup


def press(m, rid, choice, text):
    """One tap through the existing press path (askcard.tap -> manager.decide_request -> perform_confirmed), with the
    work it starts let finish."""
    async def go():
        out = await askcard.tap(m, tap_of(rid, choice, text=text))
        others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        if others:
            await asyncio.gather(*others, return_exceptions=True)
        return out
    return asyncio.run(go())


def press_work(m, req):
    """His tap on the card of the work this email asks for: (the request that holds it, what the tap did)."""
    child = work_of(m, req)
    text, _markup = deliver_card(m, child)
    return child.id, press(m, child.id, "yes", text)


def sends(m):
    return [c for c in m.send.await_args_list]


def requested_send(m, sender, *, action=DELIVER, task="Send the fall interview files on iMessage.", args=None):
    """Incident A up to the card: the run reads, finds the files, and requests the send on iMessage (to Sam Lee, or as
    `args` says)."""
    req = start(m, sender, action=action, task=task)
    tools = run_tools(req) | {outcomes.SEND_TOOL}
    assert held_by_run(m, req, READS[0], {"user_google_email": ACCOUNT, "query": "fall interviews"})[0] == "allow"
    m.store.set_state(req.id, "running")
    from tests.test_prepare import check
    # Progress chatter to him while the work runs is still refused: he hears of the work once, from its card.
    chatter = check(m, m.store.get_request(req.id), outcomes.SEND_TOOL, {"to": "me", "text": "Working on it."},
                    allowed=tools)
    assert chatter[0] == "deny" and chatter[1].startswith("Work done first tells")
    assert m.store.note_prepared_why(req.id, "He asked for the files today.", ready=READY)
    got = check(m, m.store.get_request(req.id), outcomes.SEND_TOOL, dict(args or TO_SAM), allowed=tools)
    assert got[0] == "deny" and got[1].startswith(permhook.HELD_PREFIX) and got[2] == "prepare"   # requested, held
    assert sends(m) == []                                                     # nothing sent
    return finish(m, req)


# ---------------------------------------------------------------------------------------------
# A: the requested delivery, from his own proven address
# ---------------------------------------------------------------------------------------------

def test_incident_a_his_own_email_requests_the_send_and_sends_nothing(a):
    req = requested_send(a, f"Alex Gray <{OWNER_ADDR}>")
    assert mailwork.SENDER_OWNER in req.prompt and prepare.OWN_LINE.strip()[:40] in req.prompt
    assert req.state == "pending" and req.status["confirm"]["tool"] == outcomes.SEND_TOOL
    text, markup = deliver_card(a, req)
    shown = visible(text)
    # His own email: no reply to himself; the send is the card's first button, said in Will do.
    assert labels(markup) == ["Send on iMessage", "Edit", "Skip"]
    assert cardspec.kind_of(a.store.get_request(req.id)) == "email own"
    assert cardspec.REPLY_HEADING not in shown and cardspec.DONE + "\n" not in shown
    head, lines, _reply = cardspec.blocks_of(text)[0]
    will = "\n".join(lines)
    assert head == "I would send"                         # his own card's main write, under its own phrase
    assert will.startswith("What: Send to Sam Lee on iMessage: The fall interview files you asked for.")
    assert f"Files: {NAMES}" in will and "fall-interviews/" not in shown
    assert shown.index(cardspec.ORIGINAL) < shown.index(cardspec.WHAT_I_DID) < shown.index(head)
    assert cardspec.validate("email own", text, markup, []) == []
    assert sends(a) == []


def test_incident_a_the_press_carries_out_exactly_that_send_once_then_done(a):
    req = requested_send(a, f"Alex Gray <{OWNER_ADDR}>")
    text, _ = deliver_card(a, req)
    out = press(a, req.id, "yes", text)
    assert out["result"] == "approved"
    assert len(sends(a)) == 1
    target, words, mode, meta = sends(a)[0].args[:4]
    assert mode == "imessage" and target == "imessage:+15555550123"
    assert words == TO_ME["text"] and meta.get("generated_files") == FILES
    fresh = a.store.get_request(req.id)
    assert fresh.state == "done"
    assert readycard.done_entries(fresh)[0]["lines"] == ["Sent 2 files to Sam Lee on iMessage", f"Files: {NAMES}"]
    # The card's state after the approved write: a Done block, no write left to tap.
    data = readycard.email_data(fresh, manager=a)
    after, _ = cardspec.email_card(data, "plain", req=fresh)
    assert f"{cardspec.DONE}\nSent 2 files to Sam Lee on iMessage\nFiles: {NAMES}" in after
    assert "I would " not in after and data["writes"] == []
    assert cardspec.validate("email own", after, None, [], done=True) == []
    # A second press does nothing.
    again = press(a, req.id, "yes", text)
    assert again["result"] != "approved" and len(sends(a)) == 1


def test_incident_a_a_send_that_reaches_only_him_goes_with_no_card(a, monkeypatch):
    raised = []
    monkeypatch.setattr(a, "send_to_approver", lambda *x, **kw: raised.append((x, kw)) or asyncio.sleep(0))
    req = requested_send(a, f"Alex Gray <{OWNER_ADDR}>", args=TO_ME)
    assert len(sends(a)) == 1 and sends(a)[0].args[0] == "imessage:conv-owner-test"
    assert sends(a)[0].args[3].get("generated_files") == FILES
    fresh = a.store.get_request(req.id)
    assert fresh.state == "done" and [k for _x, k in raised if k.get("ask")] == []


def test_incident_a_a_changed_call_is_not_the_one_approved(a):
    req = requested_send(a, f"Alex Gray <{OWNER_ADDR}>")
    text, _ = deliver_card(a, req)
    status = dict(a.store.get_request(req.id).status)
    status["confirm"] = {**status["confirm"], "args": {**TO_SAM, "files": FILES[:1] + ["/tmp/other/secret.pdf"]}}
    a.store.set_state(req.id, "pending", status=status)
    out = press(a, req.id, "yes", text)
    assert out["result"] != "approved" and sends(a) == []


def test_incident_a_skip_sends_nothing_and_closes_it(a):
    req = requested_send(a, f"Alex Gray <{OWNER_ADDR}>")
    text, _ = deliver_card(a, req)
    out = press(a, req.id, "no", text)
    assert out["result"] == "rejected" and sends(a) == []
    assert a.store.get_request(req.id).state == "rejected"


def test_incident_a_a_comment_prepares_it_again_and_sends_nothing(a):
    req = requested_send(a, f"Alex Gray <{OWNER_ADDR}>")
    text, _ = deliver_card(a, req)
    assert press(a, req.id, "edit", text)["result"] == "editing"
    out = asyncio.run(a.decide_request(req.id, "edit", actor="owner", source="telegram", note="Only the first file."))
    assert out.get("ok") is not False
    fresh = a.store.get_request(req.id)
    assert "Only the first file." in fresh.prompt and sends(a) == []


def test_incident_a_from_a_proven_role_member_the_same_request_and_press(a):
    person(a, "Dana Reyes", "dana@example.org", "club officer", [SITE_WRITE, SITE_READ])
    req = requested_send(a, "Dana Reyes <dana@example.org>")
    assert "This email is from Dana Reyes, club officer, confirmed." in req.prompt
    text, markup = deliver_card(a, req)
    # Someone else's email gets its reply on one card and the requested send on another.
    assert labels(markup) == ["Send", "Draft", "Edit", "Skip"] and sends(a) == []
    assert labels(card(a, work_of(a, req))[1]) == ["Send on iMessage", "Edit", "Skip"]
    assert work_of(a, req).status["confirm"]["tool"] == outcomes.SEND_TOOL
    assert press_work(a, req)[1]["result"] == "approved" and len(sends(a)) == 1
    assert sends(a)[0].args[2] == "imessage"
    a.caller.perform.assert_not_awaited()                         # the reply was not sent: it waits on its own Send
    assert a.store.get_request(req.id).state == "pending"


def test_incident_a_from_an_unknown_sender_no_widening_and_the_same_request(a):
    req = requested_send(a, "Pat Doe <pat@example.com>")
    assert req.scopes == NO_WEB and mailwork.SENDER_UNKNOWN in req.prompt
    text, markup = deliver_card(a, work_of(a, req))
    assert labels(markup)[0] == "Send on iMessage" and sends(a) == []
    assert "Note: " + cardspec.SENDER_UNKNOWN in visible(text)


def test_incident_a_the_files_to_another_person_are_requested_too(a):
    req = start(a, f"Alex Gray <{OWNER_ADDR}>", action="Send the fall interview files to Sam Lee on iMessage",
                task="Send the fall interview files to Sam Lee.")
    from tests.test_prepare import check
    a.store.set_state(req.id, "running")
    assert a.store.note_prepared_why(req.id, "He asked for the files to go to Sam.", ready=READY)
    to_sam = {"to": "Sam Lee", "surface": "imessage", "text": "The fall interview files.", "files": list(FILES)}
    got = check(a, a.store.get_request(req.id), outcomes.SEND_TOOL, to_sam, allowed=run_tools(req) | {outcomes.SEND_TOOL})
    assert got[0] == "deny" and got[1].startswith(permhook.HELD_PREFIX)
    req = finish(a, req)
    text, markup = deliver_card(a, req)
    assert labels(markup) == ["Send on iMessage", "Edit", "Skip"] and sends(a) == []
    assert f"Send to Sam Lee on iMessage: The fall interview files.\nFiles: {NAMES}" in visible(text)


def test_the_held_request_is_not_a_refusal_in_the_runs_record():
    reason = f"{permhook.HELD_PREFIX} If he says yes it runs exactly as written."
    assert reason.startswith(permhook.HELD_PREFIX)
    src = Path(permhook.__file__).with_name("executor.py").read_text(encoding="utf-8")
    assert "requested_steps.append" in src and '"requested": [' in src


# ---------------------------------------------------------------------------------------------
# B: the site change; the reply's Send and Draft are always on the card
# ---------------------------------------------------------------------------------------------

def site_card(m, body, *, ask=None):
    person(m, "Dana Reyes", "dana@example.org", "club officer", [SITE_WRITE, SITE_READ])
    req = start(m, "Dana Reyes <dana@example.org>",
                action="Change Dana Reyes's position on the club site from Co-President to Grand Admiral",
                task="Reply to Dana Reyes about the title change.")
    p = dict(m.store.get_request(req.id).status["prepare"])
    p["item"] = {**p["item"], replydraft.ITEM_KEY: {"to": ["Dana Reyes <dana@example.org>"], "cc": [],
                                                   "subject": "Re: Club", "body": body}}
    m.store.put_status(req.id, "prepare", p)
    assert m.store.note_prepared_why(req.id, "The change Dana asked for.", ready=SITE_READY)
    decision_ = held_by_run(m, req, SITE_TOOL, SITE_ARGS)
    assert decision_[0] == "deny" and decision_[1].startswith(permhook.HELD_PREFIX)
    return req


def test_incident_b_the_cards_buttons_will_do_and_reply(m):
    req = site_card(m, DOING)
    assert "This email is from Dana Reyes, club officer, confirmed." in req.prompt
    req = finish(m, req)
    assert req.state == "pending" and req.status["confirm"]["tool"] == SEND       # the reply, built by code
    reply, reply_markup = card(m, req)
    assert labels(reply_markup) == ["Send", "Draft", "Edit", "Skip"]
    assert "being changed" in visible(reply) and "checks out" not in visible(reply)
    assert cardspec.validate("email ready", reply, reply_markup, []) == []
    text, markup = card(m, work_of(m, req))
    shown = visible(text)
    assert labels(markup) == ["Update member", "Edit", "Skip"]
    # The steps stay in the record, not on the card at rest (the owner, 2026-12-19).
    assert cardspec.WHAT_I_DID not in shown and "1. Read Dana Reyes's email" not in shown
    head, lines, _reply = next(b for b in cardspec.blocks_of(text) if not b[2])
    assert head == "I would change" and len(cardspec.blocks_of(text)) == 1
    assert "Dana Reyes's position on the club site: Co-President → Grand Admiral" in lines
    assert cardspec.validate("ready", text, markup, []) == []
    m.caller.perform.assert_not_awaited()
    # His tap on the work's button carries out exactly that call, once; the reply still waits on its own card.
    child, out = press_work(m, req)
    assert out["result"] == "approved"
    m.caller.perform.assert_awaited_once_with(SITE_TOOL, SITE_ARGS)
    assert readycard.done_entries(m.store.get_request(child))
    assert m.store.get_request(req.id).state == "pending"


def test_incident_b_a_reply_that_looks_into_it_is_prepared_again_then_drafted_directly(m, monkeypatch):
    req = site_card(m, LOOKING)
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": True}))
    again = m.store.get_request(req.id)
    assert again.state == "approved" and prepare.DOING_WHY in again.prompt        # once more, told why
    assert again.status["prepare"]["reply_retried"] is True

    async def model(system, prompt):
        return json.dumps({"response": {"to": ["Dana Reyes <dana@example.org>"], "cc": [], "subject": "Re: Club",
                                        "body": DOING}})
    monkeypatch.setattr(prepare, "ask_model", model)
    m.store.set_state(req.id, "running")
    assert m.store.note_prepared_why(req.id, "The change Dana asked for.", ready=SITE_READY)
    from tests.test_prepare import check
    assert check(m, m.store.get_request(req.id), SITE_TOOL, dict(SITE_ARGS),
                 allowed=run_tools(req))[1].startswith(permhook.HELD_PREFIX)
    req = finish(m, req)
    text, markup = card(m, req)
    assert labels(markup) == ["Send", "Draft", "Edit", "Skip"]
    assert labels(card(m, work_of(m, req))[1]) == ["Update member", "Edit", "Skip"]
    assert "being changed" in visible(text) and "checks out" not in visible(text)


def test_incident_b_from_his_own_address_no_reply_to_himself(m):
    req = start(m, f"Alex Gray <{OWNER_ADDR}>",
                action="Change Alex Gray's position on the club site from Co-President to Grand Admiral",
                task="Change his position on the club site.")
    assert mailwork.SENDER_OWNER in req.prompt
    assert m.store.note_prepared_why(req.id, "The change he asked for.", ready=SITE_READY)
    assert held_by_run(m, req, SITE_TOOL, SITE_ARGS)[1].startswith(permhook.HELD_PREFIX)
    req = finish(m, req)
    text, markup = card(m, req)
    assert labels(markup) == ["Update member", "Edit", "Skip"] and cardspec.REPLY_HEADING not in visible(text)
    assert cardspec.validate("email own", text, markup, []) == []


# ---------------------------------------------------------------------------------------------
# C: a new message about a matter whose card is pending replaces that card
# ---------------------------------------------------------------------------------------------

ROW2 = {"id": "msg-title-2", "from": "Riley Park <riley@example.net>", "to": "Lakeside Rowing <rowing@example.net>",
        "date": "Fri, 18 Dec 2026 18:30:00 -0500", "subject": "Club title, one more thing",
        "body": "Hi, one more thing on the title: please make it Admiral rather than Commodore.\n\nThanks,\nRiley"}


def pending_card(m, monkeypatch):
    from tests.test_prepare import check
    from tests.test_card_spec import HELD, READY as R
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = prepared(m, action="")
    assert m.store.note_prepared_why(req.id, "Riley asked today.", ready=R)
    assert check(m, req, SEND, dict(HELD))[0] == "deny"
    req = finish(m, req)
    assert req.state == "pending"
    return req


RILEY = "Riley Park <riley@example.net>"
OWNER_HOME = "alex@example.net"


def second_email(tmp_path, monkeypatch, *, sender=RILEY, checked="pass", how="named", decided="info", on_record=True,
                 answers=None, before=None):
    """Incident C: a card is pending for Riley's email; a second email about the same title arrives. `checked`: the
    receiving system's sender check on the second email ("pass", "fail", or None: its headers cannot be read).
    `on_record`: Riley holds a record here. `answers`: sets what his mailbox and calendar answer instead."""
    from tests.test_mail_work_scopes import raw
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setenv("ARRIVE_WORK_FIRST", "1")
    settings.invalidate()
    if on_record:
        p = m.store.create_person(display="Riley Park", note="a club member")
        m.store.add_contact(p["id"], "email", "riley@example.net")
    monkeypatch.setattr(originals, "owner_addresses", lambda store=None: {OWNER_HOME})
    old = pending_card(m, monkeypatch)

    async def read(source, item, store=None):
        return originals.stored([originals.email_original(originals.email_of({**ROW2, "from": sender}), [],
                                                          title=ROW2["subject"], when="2026-12-18T23:30:00+00:00")],
                                "spec-original-2")[0]
    monkeypatch.setattr(originals, "read", read)
    domain = mailwork.address_of(sender).rsplit("@", 1)[-1]
    headers = {"pass": raw(sender),
               "fail": raw(sender, top=f"mx.google.com; dkim=fail header.i=@{domain}; dmarc=fail header.from={domain}")}

    async def read_raw(tool, args):
        if checked not in headers:
            raise RuntimeError("no such message")
        return headers[checked]
    monkeypatch.setattr(mailwork, "_read_raw", read_raw)
    if answers is not None:
        answers()
    if before is not None:
        before(m, old)
    thread = old.status["prepare"]["item"]["thread"] if how == "same thread" else "thread-title-2"
    mail = {"key": f"{SERVER}:msg-title-2", "title": ROW2["subject"], "detail": sender, "thread": thread,
            "when": "2026-12-18T23:30:00+00:00"}
    extra = {"replaces": old.id} if how == "named" else {}
    model = Model(answer([decision(mail["key"], decided, why="the title change already waiting on your yes uses "
                                   "'Commodore', so edit that card before you approve it", **extra)]))

    async def body(source, item):
        return ROW2["body"]
    out = asyncio.run(arrive.handle(m, "mail", [mail], model=model, content=body,
                                    origin={"kind": "timer", "timer_id": 8, "source": "mail"}))
    return m, channel, old, mail, out


def still_pending(m, old):
    now = m.store.get_request(old.id)
    assert now.state == "pending" and now.status["confirm"] == old.status["confirm"]
    assert readycard.REPLACED_BY not in now.status["prepare"]
    row = sg._rows(m.store, "SELECT outcome FROM prepared_actions WHERE request_id=?", (old.id,))[0]
    assert row["outcome"] == "pending"
    assert not any(e[2].startswith(readycard.REPLACED_LINE) for e in m.calls.get("edits", []) if len(e) > 2) \
        if hasattr(m, "calls") else True


@pytest.mark.parametrize("how", ["named", "same thread"])
def test_incident_c_a_second_email_from_the_same_confirmed_sender_replaces_the_card(tmp_path, monkeypatch, how):
    m, channel, old, mail, out = second_email(tmp_path, monkeypatch, how=how)
    rec = _recorded(m)[sg.item_key("mail", mail)]
    assert rec["outcome"] == "card"                                   # never a silent "kept"
    new_id = out["cards"][0]
    gone = m.store.get_request(old.id)
    assert gone.state == "done" and gone.status["prepare"][readycard.REPLACED_BY] == new_id
    row = sg._rows(m.store, "SELECT outcome FROM prepared_actions WHERE request_id=?", (old.id,))[0]
    assert row["outcome"] == "replaced" and prepare.avoided(m.store) == set()
    new = m.store.get_request(new_id)
    assert new.state == "pending" and new.status["prepare"][readycard.MARK][readycard.REPLACES] == old.id
    sent = [c for c in channel.sent if c[3].get("ask_request_id") == new_id]
    shown = visible(sent[-1][1])
    assert "replaces the earlier card" in shown.split("\n")[0]
    assert shown.index(cardspec.ORIGINAL) < shown.index("please make it Admiral") < \
        shown.index("from captain to commodore") < shown.index(cardspec.REPLY_HEADING)
    assert "edit that card" not in " ".join(visible(c[1]) for c in channel.sent)
    assert new.status["prepare"][mailwork.KEY]["sender"] == "riley@example.net"


@pytest.mark.parametrize("how", ["named", "same thread"])
@pytest.mark.parametrize("sender,checked", [("Pat Doe <pat@example.com>", "pass"), (RILEY, None), (RILEY, "fail")],
                         ids=["a stranger", "its headers unreadable", "its check failed"])
def test_a_second_email_that_may_not_replace_the_card_leaves_it_as_it_is(tmp_path, monkeypatch, how, sender, checked):
    m, channel, old, mail, out = second_email(tmp_path, monkeypatch, sender=sender, checked=checked, how=how)
    still_pending(m, old)
    assert out["cards"] == [] or old.id not in [m.store.get_request(c).status["prepare"].get(readycard.MARK, {})
                                                .get(readycard.REPLACES) for c in out["cards"]]


def test_his_own_confirmed_address_replaces_a_card_from_someone_else(tmp_path, monkeypatch):
    m, channel, old, mail, out = second_email(tmp_path, monkeypatch, sender=f"Alex Gray <{OWNER_HOME}>")
    new_id = out["cards"][0]
    assert m.store.get_request(old.id).status["prepare"][readycard.REPLACED_BY] == new_id
    new = m.store.get_request(new_id)
    rec = new.status["prepare"][mailwork.KEY]
    assert rec["who"] == mailwork.OWNER and rec["proven"] and mailwork.SENDER_OWNER in new.prompt


# ---------------------------------------------------------------------------------------------
# the check: a row for each new rule
# ---------------------------------------------------------------------------------------------

def _b(x):
    return f"{telegram.BOLD[0]}{x}{telegram.BOLD[1]}"


NEW_RULES = [
    ("a write of another kind beside the reply", lambda t, mk: (
        t, mk + [[{"text": "Update member", "callback_data": "ask:8:yes"}]], False), cardspec.TASK_RULES["one task"]),
    ("a reply with no Send or Draft", lambda t, mk: (t, [[b for b in mk[0] if b["text"] not in ("Send", "Draft")]
                                                         + [b for row in mk[1:] for b in row]], False),
     "a Draft reply with no Send or Draft and no line saying why"),
    ("carried out with no Done", lambda t, mk: (t, mk, True), "no 'Done' block though an approved write was carried out"),
]


@pytest.mark.parametrize("name,breaks,rule", NEW_RULES, ids=[r[0] for r in NEW_RULES])
def test_the_check_names_each_new_rule(name, breaks, rule, tmp_path, monkeypatch):
    monkeypatch.setenv("BLATBOT_GENERATED_DIR", str(tmp_path / "generated"))
    text, markup = good()
    t2, m2, done = breaks(text, markup)
    problems = cardspec.validate("email ready", t2, m2, [], done=done)
    assert any(rule in p for p in problems), (name, problems)


def test_a_draft_reply_with_no_buttons_passes_when_one_line_says_why():
    text, markup = good()
    bare = [[b for row in markup for b in row if b["text"] not in ("Send", "Draft")]]
    why = text + "\n\n" + telegram.ITALIC[0] + "This mailbox allows no draft or send from here" + telegram.ITALIC[1]
    assert not any("no Send or Draft" in p for p in cardspec.validate("email ready", why, bare, []))


def test_the_specification_text_names_every_heading_in_order():
    doc = cardspec.__doc__
    order = [doc.index(f"<bold>{x}</bold>") for x in (cardspec.ORIGINAL, cardspec.DONE, cardspec.REPLY_HEADING)]
    assert order == sorted(order) and "I would also" not in doc and f"<bold>{cardspec.WHAT_I_DID}</bold>" not in doc
    assert SPEC_READY["options"] == ["send", "draft"] and ROW["id"] and original()


# ---------------------------------------------------------------------------------------------
# the rule is the call's shape, never its words: a channel named, and not the one his cards come on
# ---------------------------------------------------------------------------------------------

def cards_surface(m, req):
    return ownerroute.pick(m, ask=True, req=m.store.get_request(req.id), card=True)


def ask_for(m, sender, action, task):
    from tests.test_prepare import check
    req = start(m, sender, action=action, task=task)
    m.store.set_state(req.id, "running")
    tools = run_tools(req) | {outcomes.SEND_TOOL, writekinds.CALL_TOOL}

    def call(tool, args):
        return check(m, m.store.get_request(req.id), tool, dict(args), allowed=tools)
    return req, call


@pytest.mark.parametrize("action,task", [
    ("Circulate the fall interview files to him on iMessage", "Circulate the files to him."),
    ("The fall interview files, on his phone please", "The fall interview files for him."),
], ids=["circulate", "no delivery word"])
def test_a_requested_send_is_held_whatever_the_task_says(a, action, task):
    req, call = ask_for(a, f"Alex Gray <{OWNER_ADDR}>", action, task)
    assert cards_surface(a, req) != "imessage"
    assert a.store.note_prepared_why(req.id, "He asked for the files.", ready=READY)
    got = call(outcomes.SEND_TOOL, TO_SAM)
    assert got[0] == "deny" and got[1].startswith(permhook.HELD_PREFIX)
    req = finish(a, req)
    text, markup = deliver_card(a, req)
    assert labels(markup) == ["Send on iMessage", "Edit", "Skip"] and sends(a) == []


def test_a_send_to_him_with_no_channel_or_on_the_cards_channel_is_still_refused(a):
    req, call = ask_for(a, f"Alex Gray <{OWNER_ADDR}>", DELIVER, "Send the files to him.")
    for args in ({"to": "me", "text": "Working on it."},
                 {"to": "me", "surface": cards_surface(a, req), "text": "Working on it."}):
        got = call(outcomes.SEND_TOOL, args)
        assert got[0] == "deny" and got[1].startswith("Work done first tells"), args
    p = a.store.get_request(req.id).status["prepare"]
    assert not p.get("held") and not p.get("more")                  # nothing held: the real write still fits
    assert a.store.note_prepared_why(req.id, "He asked for the files.", ready=READY)
    assert call(outcomes.SEND_TOOL, TO_ME)[1].startswith(permhook.HELD_PREFIX)
    assert sends(a) == []


def his_email_on_record(m):
    """His own person record, with an email of his, as the owner (the commander) on record."""
    p = m.store.create_person(display="Alex Gray")
    m.store.add_contact(p["id"], "telegram", f"telegram:{OWNER_TG}")
    m.store.add_contact(p["id"], "email", "alex.home@example.net")
    if m.store.commander_person_id() != p["id"]:
        with m.store._lock:
            m.store._db.execute("INSERT INTO settings(name, value) VALUES('commander_person_id', ?) ON CONFLICT(name) "
                                "DO UPDATE SET value=excluded.value", (p["id"],))
            m.store._db.commit()
    assert m.store.commander_person_id() == p["id"] and outcomes._owner_surfaces(m)["email"]["owner"]


EMAIL_ME = {"to": "me", "surface": "email", "subject": "Fall interview files", "text": "The files.", "files": []}


def emailed(a):
    his_email_on_record(a)
    req, call = ask_for(a, f"Alex Gray <{OWNER_ADDR}>", "Email the fall interview files to him", "Email him the files.")
    args = {**EMAIL_ME, "files": list(FILES)}
    assert sendpress.is_email_call(outcomes.SEND_TOOL, args, a, a.store.get_request(req.id))   # the press rule
    assert a.store.note_prepared_why(req.id, "He asked for the files by email.", ready=READY)
    got = call(outcomes.SEND_TOOL, args)
    assert got[0] == "deny" and got[1].startswith(permhook.HELD_PREFIX)
    return finish(a, req)


def test_an_email_to_him_is_held_and_never_goes_without_his_press_of_send(a):
    req = emailed(a)
    text, markup = deliver_card(a, req)
    assert labels(markup) == ["Send email", "Edit", "Skip"] and sends(a) == []
    held = a.store.get_request(req.id)
    a.store.set_state(req.id, "approved", status=held.status)            # carried out with no press on record
    asyncio.run(a.perform_confirmed(a.store.get_request(req.id)))
    assert sends(a) == []


def test_an_email_to_him_goes_on_his_press_of_send(a):
    req = emailed(a)
    text, _ = deliver_card(a, req)
    assert press(a, req.id, "yes", text)["result"] == "approved"
    assert len(sends(a)) == 1 and sends(a)[0].args[2] == "email"


def test_a_call_to_him_is_held(a):
    req, call = ask_for(a, f"Alex Gray <{OWNER_ADDR}>", "Call him when the files are in", "Call him about the files.")
    assert a.store.note_prepared_why(req.id, "He asked for a call.", ready=READY)
    got = call(writekinds.CALL_TOOL, {"to_number": "+15555550100", "purpose": "The fall interview files are in."})
    assert got[0] == "deny" and got[1].startswith(permhook.HELD_PREFIX)
    req = finish(a, req)
    text, markup = deliver_card(a, req)
    assert labels(markup) == ["Call", "Edit", "Skip"]
    assert "Call you by phone: The fall interview files are in." in visible(text)
    a.caller.perform.assert_not_awaited()

"""Made-up asks of every card kind, each sent to the owner through the real path that sends it live
(held step, prepared action, question, access ask, someone else's request, held message, a deferral),
and read back as it arrived on Telegram, as the iMessage text, and as the console's card.

Used by tests/test_card_templates.py, which pins each kind's whole card. Invented people, chats and
repos only; no model is called (every model call is a stub that returns a fixed sentence or nothing)."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, codework, ownerdeferral, ownerroute, prepare, replystyle, workactions
from inkbox_claude.gate.router import RouterOutput, RouterRequest

T0 = 1765579200.0                      # a fixed afternoon in the past: every card shows the same time
OWNER_TG = "777"
PHRASE = "Before I do this, I need your yes: {}"


def quiet_models(monkeypatch, phrase=""):
    """No model is called: a summary is never written, a held step's own sentence is `phrase`."""
    async def nothing(*a, **k):
        return ""
    monkeypatch.setattr(prepare, "ask_model", nothing)
    monkeypatch.setattr(replystyle, "summarize", nothing)


def owner_manager(tmp_path, monkeypatch, phrase=""):
    from tests.test_ask_poll import _telegram_owner
    quiet_models(monkeypatch)
    m, sent = _telegram_owner(tmp_path)
    m.approver_telegram_id = OWNER_TG
    m._phrase_confirmation = AsyncMock(return_value=PHRASE.format(phrase) if phrase else "")
    m._arm_reminder = lambda *a, **k: None
    return m, sent


def request(m, original, *, summary=None, sender=f"telegram:{OWNER_TG}", name="Robin Vale", chat="owner",
            mode="telegram", status=None, scopes=()):
    tid = m.store.create_task(summary or original, [])["id"]
    req = m.store.create_request(chat_id=chat, sender=sender, sender_name=name, mode=mode, subject="",
                                 original_message=original, summary=summary or original, scopes=list(scopes),
                                 prompt="p", state="running", task_id=tid)
    m.store._db.execute("UPDATE requests SET created_at=? WHERE id=?", (T0, req.id))
    m.store._db.commit()
    if status:
        m.store.set_state(req.id, "pending", status=status)
    return m.store.get_request(req.id)


def held(m, original, tool, args, *, summary=None):
    """A step of the owner's own request held for his yes (manager.ask_confirmation)."""
    req = request(m, original, summary=summary)
    asyncio.run(m.ask_confirmation(req, {"confirm": {"tool": tool, "args": args, "kind": "write", "about": []}}))
    return m.store.get_request(req.id)


def read_back(m, sent, req):
    """The card as it arrived: Telegram's text and buttons, the opened card, the iMessage text and the
    console's card (askcard.card_view, built as the console builds it)."""
    _, text, _, meta = [s for s in sent if (s[3] or {}).get("ask_request_id") == req.id][-1]
    from inkbox_claude.gate import cardcontract
    buttons = [b["text"] for row in cardcontract.keyboard_of(meta) for b in row]
    card = cardcontract.card_of(meta)
    opened = cardcontract.render(card, opened=True) if card is not None and cardcontract.render(card).more else None
    fresh = m.store.get_request(req.id)
    view = asyncio.run(askcard.card_view(m, fresh))
    src = asyncio.run(askcard._card_source(m, fresh))
    imessage = askcard.render_card(src["text"], fresh.id, "imessage", edit=src["held"], always=src["always"],
                                   answer=src["answer"], options=src["options"] or None, req=fresh, manager=m)[0]
    return {"telegram": telegram.visible(text), "buttons": buttons, "imessage": imessage,
            "opened": telegram.visible(opened.text) if opened is not None else "", "console": view, "req": fresh,
            "html": telegram.to_html(text), "opened_html": telegram.to_html(opened.text) if opened is not None else "",
            "keyboard": cardcontract.keyboard_of(meta),
            "opened_keyboard": opened.keyboard if opened is not None else [], "meta": meta}


# ---------------------------------------------------------------------------------------------
# one builder per card kind: (tmp_path, monkeypatch) -> read_back(...)
# ---------------------------------------------------------------------------------------------

def email_reply(tmp_path, monkeypatch):
    from tests.test_prepare import make_request, park
    m, sent = owner_manager(tmp_path, monkeypatch)
    req, _ = make_request(m)
    req = asyncio.run(park(m, req))
    return read_back(m, sent, req)


def email_new(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = held(m, "email Sam about Friday", "mcp__example-mail__send_email",
               {"to": "Sam Rivera <sam.rivera@example.com>", "subject": "Friday's plan",
                "body": "Hi Sam,\n\nShall we meet at the trailhead at 7?\n\nRobin"})
    return read_back(m, sent, req)


def email_draft(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = held(m, "draft a note to Sam about Friday", "mcp__example-google__draft_gmail_message",
               {"to": "sam.rivera@example.com", "subject": "Friday's plan",
                "body": "Hi Sam,\n\nShall we meet at the trailhead at 7?\n\nRobin"})
    return read_back(m, sent, req)


def message_telegram(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = held(m, "tell the hikers when we meet", "mcp__host__telegram_send",
               {"chat": "Weekend Hikers", "text": "See you at the trailhead at 7."})
    return read_back(m, sent, req)


def message_text(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = held(m, "text Sam that I'm late", "mcp__host__imessage_send",
               {"name": "Sam Rivera", "text": "Running ten minutes late."})
    return read_back(m, sent, req)


def message_held(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    origin = request(m, "tell Sam the trail is closed")
    req = asyncio.run(m.hold_message(origin, "telegram:4242", "The north trail is closed this weekend.",
                                     "telegram", {"contact": {"name": "Sam Rivera"}}))
    return read_back(m, sent, req)


def calendar_add(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = held(m, "put team lunch on friday", "mcp__example-google__manage_event",
               {"action": "create", "summary": "Team lunch", "start_time": "2026-12-18T12:00:00-05:00",
                "end_time": "2026-12-18T13:00:00-05:00"})
    return read_back(m, sent, req)


def calendar_invite(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = held(m, "invite Sam to team lunch on friday", "mcp__example-google__manage_event",
               {"action": "create", "summary": "Team lunch", "start_time": "2026-12-18T12:00:00-05:00",
                "end_time": "2026-12-18T13:00:00-05:00", "attendees": ["Sam Rivera <sam.rivera@example.com>"]})
    return read_back(m, sent, req)


def calendar_change(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = held(m, "move team lunch to 1", "mcp__example-google__manage_event",
               {"action": "update", "summary": "Team lunch", "start_time": "2026-12-18T13:00:00-05:00",
                "end_time": "2026-12-18T14:00:00-05:00"})
    return read_back(m, sent, req)


def calendar_cancel(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = held(m, "cancel team lunch", "mcp__example-google__manage_event",
               {"action": "delete", "summary": "Team lunch"})
    return read_back(m, sent, req)


def merge(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = request(m, "fix the cart total on the shop")
    status = {"confirm": {"tool": codework.MERGE_TOOL, "kind": "merge", "about": [], "args": {
        "pr": "https://github.com/acme/shop/pull/12", "repo": "acme/shop",
        "summary": "fixing the cart total on the checkout page"}}}
    asyncio.run(m.ask_confirmation(req, status))
    return read_back(m, sent, m.store.get_request(req.id))


def agent(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = request(m, "the cart total is wrong on the shop, fix it")
    status = {"confirm": {"tool": workactions.START_AGENT, "kind": "agent", "about": [], "args": {
        "repo": "acme/shop", "brief": "Fix the cart total on the checkout page. It double counts the "
                                      "shipping line when a coupon is applied."}}}
    asyncio.run(m.ask_confirmation(req, status))
    return read_back(m, sent, m.store.get_request(req.id))


def agent_no_brief(tmp_path, monkeypatch):
    """A launch whose brief is missing (put under another name): the case from this week."""
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = request(m, "lock down the repo", summary="a task")
    status = {"confirm": {"tool": workactions.START_AGENT, "kind": "agent", "about": [],
                          "args": {"task": "Make the example repo private."}}}
    asyncio.run(m.ask_confirmation(req, status))
    return read_back(m, sent, m.store.get_request(req.id))


def submit(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch, phrase="submit lab report 3 for Biology 101.")
    req = held(m, "turn in my lab report", "mcp__brightspace__bs_submit_assignment",
               {"course_name": "Biology 101", "assignment_name": "Lab report 3", "file_path": "/tmp/lab3.pdf"})
    return read_back(m, sent, req)


def reaction(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = held(m, "thumbs up Sam's message", "mcp__example-chat__react_message", {"to": "Sam Rivera", "emoji": "👍"})
    return read_back(m, sent, req)


def web_click(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch, phrase="click Send Reset Link on the tracker sign-in page.")
    req = held(m, "reset my tracker password", "mcp__playwright__browser_click",
               {"element": "Send Reset Link button", "ref": "e12"})
    return read_back(m, sent, req)


def page_console(tmp_path, monkeypatch):
    """A read of a page's console: the case from this week (it was headed "Send")."""
    m, sent = owner_manager(tmp_path, monkeypatch,
                            phrase="check the browser console error messages to see why the logos do not move.")
    req = held(m, "why do the logos not move on the club site?", "mcp__playwright__browser_console_messages",
               {"level": "error"})
    return read_back(m, sent, req)


def tool(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch, phrase="mark the Harbor renewal deal as won.")
    req = held(m, "mark the harbor deal won", "mcp__example-crm__update_deal", {"name": "Harbor renewal", "stage": "won"})
    return read_back(m, sent, req)


def tool_bare(tmp_path, monkeypatch):
    """A tool whose name is one word and whose call names nothing."""
    m, sent = owner_manager(tmp_path, monkeypatch, phrase="restart the tracker.")
    req = held(m, "restart the tracker", "mcp__example-deploy__restart", {})
    return read_back(m, sent, req)


def access(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = request(m, "when is our next club meeting?", sender="telegram:4242", name="Sam Rivera", chat="tg:4242")
    asyncio.run(m.handle_access_ask(req, {"access_request": {"scopes": ["calendar"], "why": "To see the meeting times."},
                                          "session_id": "s"}))
    return read_back(m, sent, m.store.get_request(req.id))


def question(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    q = "Which sign-in should I use on the tracker login page?"
    status = {"deferred": {"kind": "ask", "id": "q-1", "session_id": "", "input": {"question": q}},
              "ask": {"question": q, "kind": "input", "options": ["The team account", "My own account"]}}
    req = request(m, "log in to the tracker and check the board")
    m.store.set_state(req.id, "pending", status=status)
    req = m.store.get_request(req.id)
    asyncio.run(m.handle_ask(req, req.status))
    return read_back(m, sent, m.store.get_request(req.id))


def _permission(tmp_path, monkeypatch, *, options=None, sender=f"telegram:{OWNER_TG}", name="Robin Vale",
                chat="owner"):
    m, sent = owner_manager(tmp_path, monkeypatch)
    q = "Shall I add the finer filters to the shop's Orders page as a backend and frontend change?"
    ask = {"question": q, "kind": "permission"}
    if options is not None:
        ask["options"] = options
    status = {"deferred": {"kind": "ask", "id": "q-2", "session_id": "", "input": dict(ask)}, "ask": dict(ask)}
    req = request(m, "for the orders page please add finer filters. send update when done", summary="Is this done",
                  sender=sender, name=name, chat=chat)
    m.store.set_state(req.id, "pending", status=status)
    req = m.store.get_request(req.id)
    asyncio.run(m.handle_ask(req, req.status, notify_sender=False))
    return {**read_back(m, sent, m.store.get_request(req.id)), "manager": m}


def permission_question(tmp_path, monkeypatch):
    """A run's yes-or-no question on the owner's own request, with its own two answers."""
    return _permission(tmp_path, monkeypatch, options=["Yes, the shop", "Not now"])


def permission_question_bare(tmp_path, monkeypatch):
    """The same with no answers given: it is answered Yes or No."""
    return _permission(tmp_path, monkeypatch)


def permission_question_for_someone(tmp_path, monkeypatch):
    """A run's yes-or-no question on someone else's request."""
    return _permission(tmp_path, monkeypatch, options=["Yes, the shop", "Not now"], sender="telegram:4242",
                       name="Sam Rivera", chat="tg:4242")


def someone_elses_request(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = request(m, "can you add the hike photos to the shared folder?", summary="Add the hike photos to the shared folder",
                  sender="telegram:4242", name="Sam Rivera", chat="tg:4242", scopes=["drive"])
    m.store.set_state(req.id, "pending")
    asyncio.run(m.send_approval_text(m.store.get_request(req.id)))
    return read_back(m, sent, m.store.get_request(req.id))


def start(tmp_path, monkeypatch):
    m, sent = owner_manager(tmp_path, monkeypatch)
    req = request(m, "build the trail map page", summary="Build the trail map page", status={"confirm_start": True})
    asyncio.run(m.send_approval_text(req))
    return read_back(m, sent, m.store.get_request(req.id))


GROUP = "Weekend Hikers"
ASKER = "Sam Rivera"
WRAPPED = (f"[telegram group: {GROUP} | from: {ASKER} | your reply goes to the whole group; "
           "answer only what was asked of you]\n"
           "can you share the trail map with the group?")


def _deferral(tmp_path, monkeypatch, *, permissions=False, summary="Share the trail map with the group"):
    from tests.test_group_plain_talk import _manager
    quiet_models(monkeypatch)
    real = ownerroute.pick
    monkeypatch.setattr(ownerroute, "pick", lambda manager, **kw: "telegram" if kw.get("ask") else real(manager, **kw))
    m, sent = _manager(tmp_path, "")
    s = m.get("tg:-100")
    s.mode = "telegram"
    s.reply_meta = {"sender": "telegram:4242", "to": "-100", "telegram_chat_id": "-100", "telegram_user_id": "4242",
                    "conversation_kind": "group", "group_title": GROUP, "contact": {"name": ASKER}}
    m.store.set_thread(s.chat_id, "idle", s.mode, s.reply_meta)
    s.inbound_id = m.store.add_message(s.chat_id, "inbound", WRAPPED, s.mode)
    out = None if permissions else RouterOutput(needs_owner=True, request=RouterRequest(
        summary=summary, scopes=["web"], prompt="answer"))
    asyncio.run(ownerdeferral.open_ask(s, WRAPPED, out, permissions=permissions))
    req, = m.store.pending()
    m.store._db.execute("UPDATE requests SET created_at=? WHERE id=?", (T0, req.id))
    m.store._db.commit()
    asyncio.run(m.send_approval_text(m.store.get_request(req.id)))
    return read_back(m, sent, m.store.get_request(req.id))


def deferral(tmp_path, monkeypatch):
    """A request from another person in a group, waiting on the owner: the case from this week."""
    return _deferral(tmp_path, monkeypatch)


def deferral_thin(tmp_path, monkeypatch):
    """The same, when what they asked is a fragment: who and where name it."""
    return _deferral(tmp_path, monkeypatch, summary="That was for")


def deferral_roles(tmp_path, monkeypatch):
    return _deferral(tmp_path, monkeypatch, permissions=True)


def email_draft_delete(tmp_path, monkeypatch):
    """The card the owner got on 2026-12-16 ("Draft to someone"), rebuilt with invented words: a run deleting an
    old duplicate draft (and wrongly passing a body), on a request he added a second message to while it ran."""
    from inkbox_claude.gate import wording
    m, sent = owner_manager(tmp_path, monkeypatch)
    merged = ("make sure the trail notes are in my drafts. they aren't there.\n\n"
              + wording.steer_note("Robin Vale", "and each one should have the map attached."))
    req = held(m, merged, "mcp__example-google__draft_gmail_message",
               {"action": "delete", "draft_id": "r-old-2", "subject": "Trail notes", "body": "Old words."},
               summary="Trail notes in drafts")
    return read_back(m, sent, req)


KINDS = {
    "email reply": email_reply, "email": email_new, "email draft": email_draft,
    "email draft: delete": email_draft_delete,
    "Telegram message": message_telegram, "text": message_text, "held message": message_held,
    "calendar: add": calendar_add, "calendar: invite": calendar_invite, "calendar: change": calendar_change,
    "calendar: cancel": calendar_cancel, "merge": merge, "agent": agent, "agent without its brief": agent_no_brief,
    "submission": submit, "reaction": reaction, "web step": web_click, "page console read": page_console,
    "other tool": tool, "other tool, one-word name": tool_bare, "access": access, "question": question,
    "yes-or-no question": permission_question, "yes-or-no question without answers": permission_question_bare,
    "yes-or-no question on someone else's request": permission_question_for_someone,
    "someone else's request": someone_elses_request, "start": start, "request from someone in a group": deferral,
    "request from someone in a group, a fragment": deferral_thin, "roles question from someone in a group": deferral_roles,
}

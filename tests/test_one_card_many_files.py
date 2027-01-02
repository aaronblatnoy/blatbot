"""A request to send several files to one place is one card and one send, and the talk around it stays short.

Covered here, each through the real paths with the model, the channel and the run replaced (every name is invented, no
network): one card that names every file (gate/sentmedia.py, gate/understand.py), a change to it that lays out one card
with no question (gate/heldedit.py), work called off for good (gate/calloff.py), nothing that reaches only the owner is
asked of him and no reaction is proposed (gate/ownchat.py), and no line about waiting while a card waits.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (approvalcard, askcard, calloff, cardspec, dmfloor, editanswer, heldedit, imagetool,
                                outcomes, ownchat, permhook, prepare, runguard, schedprop, sentmedia, wording)

from test_convrecord import TG, owner_session
from test_replyfiles import GROUP, clip, group, model, photo  # noqa: F401 - model is a fixture
from test_sent_context import OWNER_TG, make_manager, sent_row
from test_understand import decision
from tests.quiet import until_quiet

TEAM = "Harbor Team Chat"
HEX = ("105b4c9af5d8428eb417d4e4a4f3fff6", "588da68ef6904ab99835104c78484d58", "09d7de5540aa49b796e6d44a34d7d5ca")
SHOWN = (("Lighthouse overhead swing, full speed, from two sides", HEX[0]), ("Lighthouse level sweep, full speed", HEX[1]),
         ("Lighthouse stepping thrust, full speed", HEX[2]))


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    gen = tmp_path / "generated"
    (gen / "proof").mkdir(parents=True)
    monkeypatch.setattr(imagetool, "GENERATED_DIR", gen)
    monkeypatch.setenv("FILE_STORE_DIR", str(tmp_path / "files"))
    monkeypatch.setenv("ASKS_CHANNEL", "start")
    monkeypatch.setattr(telegram, "enabled", lambda: True)
    runguard.reset()
    dmfloor.reset()
    sentmedia._told.clear()
    return gen


@pytest.fixture
def chat(tmp_path, clean):
    """His chat, where three clips were sent to him minutes ago, and a group they can go to."""
    m, sent = make_manager(tmp_path)
    group(m)
    m.clips = [clip(clean, f"{name}.mp4") for _c, name in SHOWN]
    m.refs = [f"S{sent_row(m, 'owner', TG, caption, ago=600 - 100 * n, pid=f'tg:{OWNER_TG}:{500 + n}', meta={'generated_videos': [str(p)]})}"
              for n, ((caption, _h), p) in enumerate(zip(SHOWN, m.clips))]
    return m, sent


def say(m, *texts, gap=0.15):
    async def go():
        for text in texts:
            s = owner_session(m)
            s.reply_meta["_inbox_arrived_at"] = time.time()
            await s.handle_inbound(text, "telegram", dict(s.reply_meta))
            await asyncio.sleep(gap)
    asyncio.run(go())


def cards(sent):
    return [(telegram.visible(t), meta) for _c, t, _m, meta in sent if meta.get("ask_request_id")]


def words(sent):
    return [telegram.visible(t) for _c, t, _m, _meta in sent]


def file_lines(text):
    return [ln for ln in text.splitlines() if ln.startswith("File: ")]


def ask_for_three(m, model):    # noqa: F811
    model["answer"] = decision(wants="forward", forward={"to": "harbor team chat", "items": list(m.refs), "words": ""},
                               name="Send the lighthouse clips to the team", refers_to={"ref": m.refs[0], "what": "the clips"})
    say(m, "send the lighthouse videos to harbor team chat")


def the_ask(m):
    waiting = m.store.pending()
    assert len(waiting) == 1, [r.summary for r in waiting]
    return waiting[0]


# --- one card, every file, one yes ------------------------------------------------------------------------------

def test_three_files_for_one_chat_are_one_card_that_names_each_and_one_yes_sends_them_all(chat, model):    # noqa: F811
    m, sent = chat
    ask_for_three(m, model)
    assert m.executor.ran == []                                         # nothing searched, no run
    assert len(cards(sent)) == 1
    text, meta = cards(sent)[0]
    assert file_lines(text) == ["File: Lighthouse overhead swing.mp4", "File: Lighthouse level sweep.mp4",
                                "File: Lighthouse stepping thrust.mp4"]
    req = the_ask(m)
    raw = next(t for _c, t, _m, mt in sent if mt.get("ask_request_id"))
    assert cardspec.validate(cardspec.HELD, raw, meta["telegram_buttons"], task=approvalcard.data(req, manager=m)) == []

    async def yes():
        await m.decide_request(req.id, "yes", source="telegram card")
        await until_quiet()
    before = len(cards(sent))
    asyncio.run(yes())
    rows = m.store._db.execute("SELECT meta_json FROM outbox WHERE target LIKE ?", (f"%{GROUP[3:]}%",)).fetchall()
    assert len(rows) == 1                                               # one send
    out = json.loads(rows[0]["meta_json"])
    assert out["generated_videos"] == [str(p) for p in m.clips] and out["as_album"] is True
    assert len(cards(sent)) == before and m.store.pending() == []       # and no further card


def test_the_channel_sends_them_as_one_album(monkeypatch, tmp_path):
    from inkbox_claude.gateway import InkboxGateway as Gateway
    seen = []

    async def album(chat_id, items):
        seen.append([(i["kind"], i["caption"]) for i in items])
        return [900 + n for n in range(len(items))], {}
    monkeypatch.setattr(telegram, "send_album", album)
    monkeypatch.setattr(telegram, "shadow", lambda: False)
    g = Gateway.__new__(Gateway)
    g._tg_turn, g._tg_answered = {}, {}
    got = asyncio.run(g.send_to_contact(GROUP, "Three clips", "telegram", {
        "telegram_chat_id": GROUP[3:], "generated_videos": ["/a.mp4", "/b.mp4", "/c.mp4"], "as_album": True}))
    assert seen == [[("clip", "Three clips"), ("clip", ""), ("clip", "")]] and got["id"] == f"{GROUP}:900"


def test_what_an_album_cannot_hold_goes_on_and_a_late_failure_never_repeats_the_first(monkeypatch):
    from inkbox_claude.gateway import InkboxGateway as Gateway
    seen = []

    async def album(chat_id, items):
        if seen:
            raise RuntimeError("the channel said no")
        seen.append(len(items))
        return [900 + n for n in range(len(items))], {}
    monkeypatch.setattr(telegram, "send_album", album)
    monkeypatch.setattr(telegram, "shadow", lambda: False)
    g = Gateway.__new__(Gateway)
    got = asyncio.run(g._send_together("1", "Clips", {"generated_videos": [f"/{n}.mp4" for n in range(12)]}))
    assert seen == [10] and set(got["failed"]) == {"10", "11"} and got["id"] == "tg:1:900"
    seen.append(0)
    with pytest.raises(RuntimeError):                                   # nothing went: tried again as any send
        asyncio.run(g._send_together("1", "Clips", {"generated_videos": ["/a.mp4", "/b.mp4"]}))


def test_clips_he_was_sent_are_found_by_caption_with_no_run_when_the_decision_names_none(chat, model):    # noqa: F811
    m, sent = chat
    model["answer"] = decision(wants="forward", forward={"to": TEAM, "words": ""}, name="Send the clips to the team",
                               refers_to={"ref": "", "what": "the overhead swing and the sweep"})
    say(m, "send the overhead swing and the sweep to harbor team chat")
    assert m.executor.ran == []
    paths = [f["path"] for f in the_ask(m).status["confirm"]["args"]["files"]]
    assert sorted(paths) == sorted(str(p) for p in m.clips[:2])


def test_several_named_and_one_not_held_is_never_a_send_of_one(chat):
    from inkbox_claude.gate import convrecord, understand
    m, _ = chat
    bare = f"S{sent_row(m, 'owner', TG, 'Words with no file', ago=30)}"
    rec = convrecord.build(owner_session(m), "send those")
    d = decision(wants="forward", forward={"to": TEAM, "items": [m.refs[0], bare]}, refers_to={"ref": m.refs[0], "what": ""})
    assert understand._forward_files(rec, d) == ([], "")
    d["forward"]["items"] = m.refs[:2]
    files, words_ = understand._forward_files(rec, d)
    assert len(files) == 2 and words_ == "Lighthouse overhead swing\nLighthouse level sweep"


def test_recent_files_are_read_from_the_chats_own_record(chat):
    m, _ = chat
    got = sentmedia.recent(m)
    assert [f["name"] for f in got] == ["Lighthouse stepping thrust.mp4", "Lighthouse level sweep.mp4",
                                        "Lighthouse overhead swing.mp4"]
    assert [f["path"] for f in sentmedia.find(got, "the lighthouse videos")] == [f["path"] for f in got]
    assert [f["name"] for f in sentmedia.find(got, "that thrust clip")] == ["Lighthouse stepping thrust.mp4"]
    assert sentmedia.find(got, "the budget spreadsheet") == []
    section = sentmedia.section(m, "send those videos to the team")
    assert all(str(p) in section for p in m.clips) and sentmedia.section(m, "what is the weather") == ""


def test_a_file_older_than_a_day_or_sent_to_someone_else_is_not_his_recent_media(chat, clean):
    m, _ = chat
    old, theirs = clip(clean, "a" * 32 + ".mp4"), clip(clean, "b" * 32 + ".mp4")
    sent_row(m, "owner", TG, "An old one", ago=30 * 3600, meta={"generated_videos": [str(old)]})
    sent_row(m, GROUP, GROUP, "For the team", ago=60, meta={"generated_videos": [str(theirs)]})
    assert {f["path"] for f in sentmedia.recent(m)} == {str(p) for p in m.clips}


def test_a_run_that_sends_one_of_several_is_told_once_to_send_them_together():
    req = SimpleNamespace(id=41, original_message="send the best videos to the team", status={})
    one = {"to": TEAM, "text": "a", "files": ["/a.mp4"]}
    assert "one send_message call" in sentmedia.send_together(req, one)
    assert sentmedia.send_together(req, one) == ""                      # the same call again goes
    assert sentmedia.send_together(req, one, ["Telegram to the team"])  # and once more after something went
    assert sentmedia.send_together(SimpleNamespace(id=42, original_message="send the sweep clip", status={}), one) == ""
    many = {**one, "files": ["/a.mp4", "/b.mp4"]}
    assert sentmedia.send_together(SimpleNamespace(id=43, original_message="send a few videos", status={}), many) == ""


def test_two_sends_to_one_place_in_one_turn_become_one():
    a = {"to": TEAM, "surface": "telegram", "text": "Swing", "files": ["/a.mp4"]}
    b = {"to": "harbor team chat", "text": "Sweep", "files": ["/b.mp4", "/a.mp4"]}
    assert sentmedia.join(a, b) == {**a, "text": "Swing\nSweep", "files": ["/a.mp4", "/b.mp4"]}
    assert sentmedia.join(a, {**b, "to": "Someone Else"}) is None and sentmedia.join(a, {"to": TEAM, "text": "x"}) is None


# --- names ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("path,caption,want", [
    (f"/x/{HEX[0]}.mp4", "Lighthouse sweep, full speed", "Lighthouse sweep.mp4"),
    ("/x/20261224-190742-clip-1.mp4", "Lighthouse sweep. Second line", "Lighthouse sweep.mp4"),
    (f"/x/{HEX[0]}.mp4", "", "Video 1.mp4"), (".mp4", "", "Video 1.mp4"), ("/x/clip-3.png", "", "Photo 1.png"),
    ("/x/24d_sweep.mp4", "Anything", "24d_sweep.mp4"), ("/x/Lease 2027.pdf", "", "Lease 2027.pdf")])
def test_every_file_has_a_name_a_person_can_read(path, caption, want):
    assert sentmedia.names([{"path": path, "caption": caption}]) == [want]


def test_two_files_never_share_a_name():
    assert sentmedia.names(["/a/clip-1.mp4", "/b/notes.pdf", "/c/notes.pdf"]) == ["Video 1.mp4", "notes.pdf", "notes 2.pdf"]


# --- what the card check refuses ----------------------------------------------------------------------------------

def held_card(chat, model):    # noqa: F811
    m, sent = chat
    ask_for_three(m, model)
    raw, meta = next((t, mt) for _c, t, _m, mt in sent if mt.get("ask_request_id"))
    return m, the_ask(m), raw, meta["telegram_buttons"]


@pytest.mark.parametrize("line", ["File: .mp4", "File:", "\U0001F4CE .mp4"])
def test_a_card_with_an_empty_file_name_fails(chat, model, line):    # noqa: F811
    m, req, raw, buttons = held_card(chat, model)
    data = approvalcard.data(req, manager=m)
    plain = telegram.visible(raw).replace("File: Lighthouse level sweep.mp4", line)
    assert any(p.startswith("a file with no name") for p in cardspec.validate(cardspec.HELD, plain, buttons, task=data))
    dropped = telegram.visible(raw).replace("File: Lighthouse level sweep.mp4\n", "")
    assert "2 of the 3 files its call carries are named on the card" in cardspec.validate(
        cardspec.HELD, dropped, buttons, task=data)


def test_a_card_whose_work_is_a_list_of_permissions_fails_for_every_kind():
    scopes = ["inbox_read", "mac_messages_read", "stored_files", "telegram_read"]
    listed = "I would:\n" + "\n".join(f"• {schedprop.short_label(s).capitalize()}" for s in scopes) + "."
    inline = f"I would {schedprop.short_labels(scopes)}."
    for block in (listed, inline):
        for kind in ("card", cardspec.HELD, "suggestion"):
            found = cardspec.validate(kind, f"You\n\n{block}\n\nWith your change: send a few.")
            assert any(p.startswith("a list of what the run may use") for p in found), (kind, block)
        assert "I would" not in cardspec._plain_parts(f"You\n\n{block}\n\nWith your change: send a few.")
    real = "I would send\nTo: Harbor Team Chat\n\nMessage: I read your chats and files"
    assert cardspec.permission_blocks(real.splitlines()) == []


def test_an_ask_says_the_work_never_the_access(tmp_path):
    m, _ = make_manager(tmp_path)
    req = m.store.create_request(chat_id="c1", sender="+15550100009", sender_name="Dana Whitfield", mode="imessage",
                                 subject="", original_message="any follow ups on the lease?", summary="Lease follow-ups",
                                 scopes=["inbox_read", "telegram_read"], prompt="p", state="pending",
                                 task_id=m.store.create_task("Lease")["id"])
    face, _, opened = m.format_request(req).partition(askcard.ownertext.DETAIL)
    assert "I would do what they ask" in face and "any follow ups on the lease?" in opened
    assert schedprop.short_label("inbox_read") not in face + opened and cardspec.permission_blocks(face.splitlines()) == []
    assert schedprop.short_label("inbox_read") in askcard.access_used(req)        # on the opened card


# --- a change to what he asked for ---------------------------------------------------------------------------------

def one_clip_waits(m):
    """A card that holds one clip for the group, as a run of his paused on it."""
    task = m.store.create_task("Send the clips")
    req = m.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Owner", mode="telegram", subject="",
                                 original_message="forward the lighthouse videos to harbor team chat",
                                 summary="Send the lighthouse clips to the team", scopes=["stored_files", "telegram_read"],
                                 prompt="p", state="pending", task_id=task["id"])
    args = {"to": TEAM, "surface": "telegram", "text": "Overhead swing", "files": [str(m.clips[0])]}
    status = {"confirm": {"tool": outcomes.SEND_TOOL, "args": args, "about": [TEAM], "kind": "send"},
              "deferred": {"id": "t1", "name": outcomes.SEND_TOOL, "input": args, "kind": "send", "session_id": "s-1"}}
    asyncio.run(m.ask_confirmation(m.store.get_request(req.id), status))
    return m.store.get_request(req.id)


@pytest.fixture
def editor(monkeypatch):
    """The one turn that changes a held call, answered by the test; what it was given is kept."""
    box = {"answer": {}, "prompts": []}

    async def fake(system, prompt, *a, **k):
        box["prompts"].append(json.loads(prompt.split("\nYour last answer")[0]))
        return json.dumps(box["answer"])
    monkeypatch.setattr(prepare, "ask_model", fake)
    return box


ALL = ["Lighthouse overhead swing.mp4", "Lighthouse level sweep.mp4", "Lighthouse stepping thrust.mp4"]


def test_a_follow_up_that_changes_the_ask_lays_out_one_card_and_asks_nothing(chat, model, editor):    # noqa: F811
    m, sent = chat
    req = one_clip_waits(m)
    model["answer"] = decision(wants="answer_open_ask", refers_to={"ref": f"Q{req.id}", "what": "the card"},
                               answer="edit: send a few clips, not just one")
    editor["answer"] = {"changes": {"files": ALL, "text": "Three lighthouse clips"}}
    start = len(sent)
    say(m, "send a few.")
    fresh = the_ask(m)
    assert fresh.id == req.id
    args = fresh.status["confirm"]["args"]
    assert [sentmedia._path(f) for f in args["files"]] == [str(p) for p in m.clips]
    assert fresh.status["deferred"]["input"] == args and fresh.status["deferred"][heldedit.ASKED]["files"] == [str(m.clips[0])]
    assert [x["name"] for x in editor["prompts"][0]["files that can be added"]] == ALL[:0:-1]       # by what they show
    assert not any(editanswer.QUESTION in w for w in words(sent))
    assert not any("I would:" in w for w in words(sent[start:]))
    assert file_lines(cards(sent)[-1][0]) == [f"File: {n}" for n in ALL] if len(cards(sent)) > 1 else True
    assert m.executor.ran == []


def test_a_change_the_held_call_cannot_carry_goes_back_to_the_work_never_to_a_card_of_permissions(chat, editor, monkeypatch):
    m, sent = chat
    req = one_clip_waits(m)
    editor["answer"] = {"cannot": "a different kind of action"}
    ran = []

    async def execute(r, **kw):
        ran.append((r.id, kw, m.store.get_request(r.id).status))
    monkeypatch.setattr(m, "execute", execute)
    start = len(sent)

    async def go():
        await m.decide_request(req.id, "edit", source="telegram card", note="put them in one long film first")
        await until_quiet()
    asyncio.run(go())
    assert len(ran) == 1 and ran[0][1]["resume_session"] == "s-1"
    told = ran[0][2]["deferred_decision"]
    assert told["allow"] is False and "put them in one long film first" in told["reason"] and "ONE new call" in told["reason"]
    assert "confirm" not in ran[0][2] and sent[start:] == []


def test_the_same_send_asked_again_changes_its_card_instead_of_adding_one(chat, model):    # noqa: F811
    m, _sent = chat
    req = one_clip_waits(m)
    ask_for_three(m, model)
    assert the_ask(m).id == req.id
    assert len(the_ask(m).status["confirm"]["args"]["files"]) == 3


def test_changes_is_asked_only_after_a_tap_and_once(chat):
    m, sent = chat
    req = one_clip_waits(m)
    tap = {"chat_id": OWNER_TG, "message_id": "77"}

    def asked():
        return sum(w == editanswer.QUESTION for w in words(sent))
    assert asked() == 0
    s = owner_session(m)
    s._fold_meta = {}                                       # his message is being read as he taps
    assert asyncio.run(editanswer.ask(m, m.store.get_request(req.id), tap)) is False and asked() == 0
    s._fold_meta = None
    assert asyncio.run(editanswer.ask(m, m.store.get_request(req.id), tap)) is True and asked() == 1
    assert asyncio.run(editanswer.ask(m, m.store.get_request(req.id), tap)) is False and asked() == 1


# --- calling it off -------------------------------------------------------------------------------------------------

OFF = ["drop this.", "drop it", "never mind", "ignore", "ignore this", "stop", "cancel", "i already did it", "enough",
       "i already sent them.", "that's enough.\ndrop this.", "ok, forget it"]


@pytest.mark.parametrize("text", OFF)
def test_calling_off_phrases(text):
    assert calloff.phrase(text)


@pytest.mark.parametrize("text", ["drop the second clip", "stop by the office at 5", "ignore the last one and send the sweep",
                                  "did you already send it?", "i already sent the sweep to them", "cancel my 4pm meeting",
                                  "enough clips for a film?", "yes", "send a few", "it's not enough", ""])
def test_words_that_say_something_else_are_not(text):
    assert not calloff.phrase(text)


def running(m, what="Send the lighthouse clips"):
    from test_gate import HoldingExecutor
    m.executor = HoldingExecutor()
    r = m.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Owner", mode="telegram", subject="",
                               original_message=f"please: {what}", summary=what, scopes=["web"], prompt=what,
                               state="running", task_id=m.store.create_task(what)["id"])
    return m.store.get_request(r.id)


@pytest.mark.parametrize("state", ["running", "waiting"])
@pytest.mark.parametrize("text", OFF)
def test_calling_it_off_ends_it_with_one_line(chat, model, state, text):    # noqa: F811
    m, sent = chat
    req = running(m) if state == "running" else one_clip_waits(m)
    before, requests = len(sent), len(m.store.recent_requests(limit=100))
    said = "drop this" if state == "never" else text
    say(m, said)
    new = words(sent[before:])
    assert len(new) == 1 and new[0].startswith("Stopped") and "On it" not in new[0], new
    assert m.store.get_request(req.id).state == "rejected" and m.store.pending() == []
    assert len(m.store.recent_requests(limit=100)) == requests and cards(sent[before:]) == []
    assert model["calls"] == []                             # settled by code
    assert m.store._db.execute("SELECT COUNT(*) AS n FROM followups WHERE request_id=? AND status='pending'",
                               (req.id,)).fetchone()["n"] == 0


def test_a_second_message_calling_it_off_starts_nothing(chat, model):    # noqa: F811
    """The first message stopped the work, the next ones name work that no longer runs."""
    m, sent = chat
    req = running(m)
    model["answer"] = decision(wants="stop_running", refers_to={"ref": f"R{req.id}", "what": "the clips"})
    before = len(sent)
    say(m, "that is plenty of clips for them, thanks", "drop this.", "no more of those clips please")
    new = words(sent[before:])
    assert new[0].startswith("Stopped") and set(new[1:]) <= {calloff.ALREADY}, new
    assert m.executor.ran == [] if hasattr(m.executor, "ran") else True
    assert m.store.recent_requests(limit=1)[0].id == req.id and cards(sent[before:]) == []


def test_a_stop_that_came_before_the_line_that_ended_it_is_answered_by_that_line(chat):
    m, sent = chat
    req = running(m)
    m.store.cancel_request(req.id)
    s = owner_session(m)
    s.reply_meta["_inbox_arrived_at"] = time.time() - 5
    before = len(sent)
    assert asyncio.run(calloff.handle(s, "drop this")) is True and len(sent) == before


def test_with_two_pieces_of_work_bare_words_mean_the_one_last_spoken_of(chat):
    m, _ = chat
    a, b = running(m), running(m, "Book the harbor hall")
    assert a.id != b.id
    s = owner_session(m)
    assert calloff.target(s) is None
    sent_row(m, "owner", TG, "About the first", ago=1, meta={"_request_id": a.id})
    assert calloff.target(s).id == a.id


# --- what reaches only him, and reactions ------------------------------------------------------------------------------

REACT, TEXT_HIM = "mcp__host__react_message", "mcp__host__imessage_send"


def judged(m, name, args, *, chat_id=TG, said="drop this.", **status):
    r = m.store.create_request(chat_id=chat_id, sender=f"telegram:{OWNER_TG}", sender_name="Owner", mode="telegram", subject="",
                               original_message=said, summary="s", scopes=["web"], prompt=f"p{time.time_ns()}", state="running",
                               task_id=m.store.create_task("t")["id"])
    if status:
        m.store.set_state(r.id, "running", status=status)
    from inkbox_claude.gate.executor import _is_owner_handle
    return permhook.decide(m.store.get_request(r.id), name, args, {name}, from_owner=True, protected=[OWNER_TG, "+15550100001"],
                           manager=m, confirm_sends=True, owner_handle=_is_owner_handle)


def test_a_reaction_or_a_message_to_himself_is_never_held(chat):
    m, sent = chat
    assert judged(m, REACT, {"emoji": "\U0001F44D"})[0] == "allow"
    assert judged(m, outcomes.SEND_TOOL, {"to": "me", "text": "Here it is"})[0] == "allow"
    assert judged(m, TEXT_HIM, {"chat": "+15550100001", "text": "Here it is"})[0] == "allow"
    assert m.store.pending() == [] and cards(sent) == []


def test_the_same_to_someone_else_is_still_held(chat):
    m, _ = chat
    asked = "react to their last message with a fire"
    assert judged(m, REACT, {"emoji": "\U0001F525"}, chat_id=GROUP, said=asked)[0] == "defer"
    assert judged(m, outcomes.SEND_TOOL, {"to": TEAM, "text": "Here it is"})[0] == "defer"
    assert judged(m, TEXT_HIM, {"chat": "+15550107777", "text": "Here it is"})[0] == "defer"


@pytest.mark.parametrize("said", ["drop this.", "thank you", "ok got it", "great work today"])
@pytest.mark.parametrize("prepared", [False, True])
def test_a_reaction_nobody_asked_for_is_never_put_to_him(chat, said, prepared):
    m, sent = chat
    status = {"prepare": {"item": {}, "kind": "chat"}, "feed_source": "telegram"} if prepared else {}
    decision_, reason, kind = judged(m, REACT, {"emoji": "\U0001F44D"}, chat_id=GROUP, said=said, **status)
    assert (decision_, kind) == ("deny", "reaction") and "never proposed" in reason
    assert m.store.pending() == [] and cards(sent) == []


def test_asking_for_a_reaction_is_read_from_his_words():
    def req(text):
        return SimpleNamespace(original_message=text)
    assert ownchat.asked_for_reaction(req("react to this message with a fire emoji"))
    assert ownchat.asked_for_reaction(req("give Dana's note a thumbs up"))
    for text in ("drop this.", "thank you", "send the clips to the team", "like I said, send it"):
        assert not ownchat.asked_for_reaction(req(text)), text


def test_a_held_call_that_reaches_only_him_is_carried_out_not_asked(chat, monkeypatch):
    m, sent = chat
    req = running(m)
    done = []

    async def perform(r):
        done.append(r.id)
    monkeypatch.setattr(m, "perform_confirmed", perform)
    asyncio.run(m.ask_confirmation(req, {"confirm": {"tool": outcomes.SEND_TOOL, "kind": "send", "about": ["me"],
                                                     "args": {"to": "me", "text": "Here it is"}}}))
    assert done == [req.id] and cards(sent) == []


def test_the_card_check_refuses_a_card_to_himself_and_a_reaction(chat, model):    # noqa: F811
    m, req, raw, buttons = held_card(chat, model)
    data = approvalcard.data(req, manager=m)
    assert data["to_himself"] is False
    assert "it asks him whether to send something to himself" in cardspec.validate(
        cardspec.HELD, raw, buttons, task={**data, "to_himself": True})
    assert "a reaction nobody asked for, put to him to approve" in cardspec.validate(
        cardspec.HELD, raw, buttons, task={**data, "unasked_reaction": True})
    m.store.set_state(req.id, "pending", status={"confirm": {"tool": REACT, "args": {"emoji": "\U0001F44D"}, "kind": "send"}})
    with pytest.raises(cardspec.CardRefused):
        cardspec.checked(m, m.store.get_request(req.id), "anything", [])


# --- how much is said --------------------------------------------------------------------------------------------------

def test_no_line_about_waiting_while_a_card_of_the_work_waits(chat, monkeypatch):
    m, sent = chat
    monkeypatch.setenv("GATE_SLOW_ACK_AFTER_S", "0.01")
    monkeypatch.setattr(type(m), "PROGRESS_AFTER_S", 0.05)
    req = running(m)
    waits = m.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Owner", mode="telegram", subject="",
                                   original_message="x", summary="Its card", scopes=[], prompt="q", state="pending",
                                   task_id=m.store.task_id_for_request(req.id))

    async def go():
        t = asyncio.create_task(m._ack_if_slow(owner_session(m), req))
        await asyncio.sleep(0.4)
        still = [w for w in words(sent) if w.startswith("Still on")]
        m.store.set_state(waits.id, "done")
        await asyncio.sleep(0.4)
        t.cancel()
        return still
    assert asyncio.run(go()) == []
    assert any(w.startswith("Still on") for w in words(sent))           # and once nothing waits, it may be said


def test_a_short_task_hears_no_progress_line():
    from inkbox_claude.gate import manager as gm
    assert gm.GateSessionManager.PROGRESS_AFTER_S >= 180


def test_an_addition_to_acknowledged_work_gets_no_second_acknowledgement(chat):
    m, sent = chat
    req = running(m)
    sent_row(m, "owner", TG, "On it: something else.", ago=0, meta={"_role": "ack", "_request_id": req.id + 50})
    assert m.acknowledged(req) is False                     # an acknowledgement of other work is not one of this
    s = owner_session(m)
    asyncio.run(s.ack_addition(req))
    assert words(sent) == [wording.STEER_ACK]
    sent_row(m, "owner", TG, wording.STEER_ACK, ago=0, meta={"_role": "ack"})
    asyncio.run(s.ack_addition(req))
    assert words(sent) == [wording.STEER_ACK]

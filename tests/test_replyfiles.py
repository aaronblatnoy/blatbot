"""The files a replied-to message carried travel with the reply (gate/replyfiles.py), "send this to X" is one step
with no run (gate/understand.py, a forward), the conversation record carries every message's files, and his own
chat is never silent while a run of his works (manager._ack_if_slow).

The model is never called: understand.ask_model is replaced by a fixed answer. Every name, chat and file here is
invented. No network."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude.gate import convrecord, executor, imagetool, outcomes, replyfiles, sentcontext, understand
from inkbox_claude.gate.router import RouterOutput

from test_convrecord import TG, his_message, owner_session
from test_sent_context import OWNER_TG, make_manager, sent_row
from test_understand import decision

GROUP = "tg:-100777555"
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


@pytest.fixture(autouse=True)
def _generated(tmp_path, monkeypatch):
    gen = tmp_path / "generated"
    (gen / "proof").mkdir(parents=True)
    monkeypatch.setattr(imagetool, "GENERATED_DIR", gen)
    monkeypatch.setenv("FILE_STORE_DIR", str(tmp_path / "files"))
    monkeypatch.delenv(sentcontext.KNOB, raising=False)
    return gen


@pytest.fixture
def model(monkeypatch):
    box = {"answer": decision(), "calls": [], "images": []}

    async def fake(system, user, model_name, images=None):
        user = user if isinstance(user, str) else await user
        box["calls"].append(user)
        box["images"].append(list(images or []))
        a = box["answer"]
        return (a if isinstance(a, str) else json.dumps(a)), 0.01
    monkeypatch.setattr(understand, "ask_model", fake)
    monkeypatch.setattr(understand, "observers", [])
    monkeypatch.setenv(understand.KNOB, "on")
    return box


def clip(gen, name="a1b2c3.mp4"):
    p = gen / "proof" / name
    p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    return p


def photo(gen, name="d4e5f6.png"):
    p = gen / "proof" / name
    p.write_bytes(PNG)
    return p


def group(m, title="Harbor Team Chat"):
    m.store.set_thread(GROUP, "idle", "telegram", {"conversation_kind": "group", "group_title": title,
                                                   "telegram_chat_id": GROUP[3:]})


def reply_meta(s, pid):
    meta = dict(s.reply_meta)
    meta["reply_to_message_id"] = pid
    meta["replied_to"] = {"channel": "telegram", "id": pid, "who": "assistant", "kind": "clip"}
    meta["message_id"] = f"tg:{OWNER_TG}:9001"
    return meta


async def settle(m, n=150):
    for _ in range(n):
        await asyncio.sleep(0.01)
        if m.executor.ran:
            return


# --- the lookup ---------------------------------------------------------------------------------------------

def test_a_reply_to_a_clip_the_assistant_sent_carries_the_stored_clip(tmp_path, _generated):
    m, _ = make_manager(tmp_path)
    c = clip(_generated)
    sent_row(m, "owner", TG, "The checkout flow end to end.", meta={"generated_videos": [str(c)]},
             pid=f"tg:{OWNER_TG}:501")
    meta = {"reply_to_message_id": f"tg:{OWNER_TG}:501", "replied_to": {"id": f"tg:{OWNER_TG}:501"}}
    files = replyfiles.attach(m.store, meta)
    assert [(f["kind"], f["path"]) for f in files] == [("clip", str(c))]
    assert meta["replied_to"]["files"][0]["from"].startswith("S") and meta["replied_to"]["files"][0]["size"] > 0
    assert replyfiles.attach(m.store, meta) == files                 # once: the event keeps what it carries


def test_a_reply_to_one_picture_of_an_album_is_that_picture_with_the_rest_listed(tmp_path, _generated, monkeypatch):
    m, _ = make_manager(tmp_path)
    c, p = clip(_generated), photo(_generated)
    row = sent_row(m, "owner", TG, "two pictures", pid=f"tg:{OWNER_TG}:600",
                   meta={"proof_tick": "t1", "proof_album": [{"path": str(c), "kind": "clip", "caption": "the flow"},
                                                             {"path": str(p), "kind": "photo", "caption": "after"}]})
    from inkbox_claude.gate import proofreview
    pics = [{"n": 1, "file": "flow.mp4", "message_id": "600", "outbox_id": row},
            {"n": 2, "file": "after.png", "message_id": "601", "outbox_id": row}]
    monkeypatch.setattr(proofreview, "records", lambda store: {"t1": {"chat": OWNER_TG, "pictures": pics}})
    monkeypatch.setattr(proofreview, "_load", lambda store, token: {"pictures": pics})
    first = replyfiles.lookup(m.store, f"tg:{OWNER_TG}:600")
    assert [f["name"] for f in first["files"]] == ["flow.mp4"] and [f["name"] for f in first["album"]] == ["after.png"]
    second = replyfiles.lookup(m.store, f"tg:{OWNER_TG}:601")
    assert [(f["name"], f["item"], f["of"]) for f in second["files"]] == [("after.png", 2, 2)]
    assert [f["name"] for f in second["album"]] == ["flow.mp4"]


def test_a_file_someone_sent_is_found_in_the_file_store_by_its_message(tmp_path, monkeypatch):
    from inkbox_claude import filestore
    doc = tmp_path / "inbound" / "terms.txt"
    doc.parent.mkdir()
    doc.write_text("Net 30 from the invoice date.")
    stored = filestore.add(path=str(doc), original_name="terms.txt", channel="telegram", chat_id=GROUP,
                           message_id="77", content_type="text/plain")
    assert stored
    got = replyfiles.lookup(object(), f"{GROUP}:77")
    assert [(f["kind"], f["name"]) for f in got["files"]] == [("file", "terms.txt")]


# --- what the run and the step are handed ------------------------------------------------------------------

def test_a_replied_to_photo_reaches_the_run_as_an_image_and_the_step_sees_it(tmp_path, _generated, model):
    m, _ = make_manager(tmp_path)
    p = photo(_generated)
    sent_row(m, "owner", TG, "The new header.", meta={"generated_images": [str(p)]}, pid=f"tg:{OWNER_TG}:510")
    model["answer"] = decision(wants="work", reads=["web"], name="Fix the header spacing",
                               refers_to={"ref": "", "what": "the header photo"})

    async def go():
        s = owner_session(m)
        await s.handle_inbound("the spacing here is off, fix it", "telegram", reply_meta(s, f"tg:{OWNER_TG}:510"))
        await settle(m)
    asyncio.run(go())
    assert m.executor.ran
    req = m.store.get_request(m.executor.ran[0])
    assert executor.prompt_images(req.prompt) == [str(p)]           # the run is given the picture itself
    assert model["images"][0] == [str(p)]                            # and the step saw it as an image
    assert f"stored at {p}" in req.prompt


def test_a_replied_to_document_reaches_the_run_as_a_readable_file(tmp_path, _generated, model):
    m, _ = make_manager(tmp_path)
    doc = _generated / "proof" / "notes.txt"
    doc.write_text("Launch moves to the second week of March.")
    sent_row(m, "owner", TG, "The notes.", meta={"generated_files": [str(doc)]}, pid=f"tg:{OWNER_TG}:520")
    model["answer"] = decision(wants="work", reads=["web"], name="Summarize the launch notes")

    async def go():
        s = owner_session(m)
        await s.handle_inbound("what does this say about launch?", "telegram", reply_meta(s, f"tg:{OWNER_TG}:520"))
        await settle(m)
    asyncio.run(go())
    req = m.store.get_request(m.executor.ran[0])
    assert "Launch moves to the second week of March." in req.prompt
    assert "contents as read" in req.prompt


# --- "send this to X": one step, no run ---------------------------------------------------------------------

def test_a_replied_to_clip_reaches_the_forward_handler_as_the_file_with_no_run(tmp_path, _generated, model,
                                                                              monkeypatch):
    monkeypatch.setenv("ASKS_CHANNEL", "start")          # the card comes back to the chat he asked in
    from inkbox_claude import telegram
    monkeypatch.setattr(telegram, "enabled", lambda: True)
    m, sent = make_manager(tmp_path)
    group(m)
    c = clip(_generated)
    sent_row(m, "owner", TG, "The checkout flow end to end.", meta={"generated_videos": [str(c)]},
             pid=f"tg:{OWNER_TG}:530")
    model["answer"] = decision(wants="forward", forward={"to": "harbor team chat", "words": ""},
                               name="Send the checkout clip to the team chat",
                               refers_to={"ref": "", "what": "the checkout clip"})

    async def go():
        s = owner_session(m)
        await s.handle_inbound("send this video to harbor team chat", "telegram", reply_meta(s, f"tg:{OWNER_TG}:530"))
        await asyncio.sleep(0.2)
    asyncio.run(go())
    assert m.executor.ran == []                                       # no run started
    cards = [(t, meta) for _, t, _, meta in sent if meta.get("ask_request_id")]
    assert len(cards) == 1
    text, meta = cards[0]
    req = m.store.get_request(int(meta["ask_request_id"]))
    c_ = req.status["confirm"]
    assert c_["tool"] == outcomes.SEND_TOOL and c_["args"]["to"] == "Harbor Team Chat"
    assert c_["args"]["text"] == "The checkout flow end to end."    # its own words, unchanged
    assert [f["path"] for f in c_["args"]["files"]] == [str(c)]
    assert sent[-1][0].startswith("tg:"), [(a, list(mm)) for a, _, _, mm in sent]
    # Layout A (gate/cardcontract.py): 💬 and the chat, the forwarded words, one 📎 line, one trigger line.
    from inkbox_claude.gate import cardcontract
    assert telegram.visible(text).split("\n") == [
        "💬 Harbor Team Chat", "The checkout flow end to end.", "📎 a1b2c3.mp4",
        telegram.visible(text).split("\n")[-1]]
    assert telegram.visible(text).split("\n")[-1].startswith("↩ send this video to harbor team chat · ")
    labels = [b["text"] for row in meta["telegram_buttons"] for b in row]
    assert labels == ["Send", "Skip", "More"], labels
    opened = cardcontract.render(cardcontract.card_of(meta), opened=True)
    assert "Edit" in [b["text"] for row in opened.keyboard for b in row]
    assert cardcontract.validate(opened) == [] and cardcontract.check(text, meta["telegram_buttons"],
                                                                     meta["card"]) == []
    assert meta.get("telegram_reply_to") == "9001"                   # under his own message


def test_a_forward_to_a_name_nobody_knows_goes_to_a_run_with_the_files(tmp_path, _generated, model):
    m, sent = make_manager(tmp_path)
    c = clip(_generated)
    sent_row(m, "owner", TG, "The checkout flow.", meta={"generated_videos": [str(c)]}, pid=f"tg:{OWNER_TG}:540")
    model["answer"] = decision(wants="forward", forward={"to": "the lighthouse crew", "words": ""},
                               name="Send the checkout clip to the lighthouse crew")

    async def go():
        s = owner_session(m)
        await s.handle_inbound("send this to the lighthouse crew", "telegram", reply_meta(s, f"tg:{OWNER_TG}:540"))
        await settle(m)
    asyncio.run(go())
    assert m.executor.ran
    req = m.store.get_request(m.executor.ran[0])
    assert "THE FILES HIS MESSAGE IS ABOUT" in req.prompt and str(c) in req.prompt


def test_his_yes_sends_a_stored_clip_as_a_clip_and_nothing_else_is_attachable(tmp_path, _generated):
    m, sent = make_manager(tmp_path)
    group(m)
    c = clip(_generated)
    req = m.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Owner",
                                         mode="telegram", subject="", original_message="send it", summary="Send it",
                                         scopes=["web"], prompt="p", state="pending", task_id=m.store.create_task("deploy check")["id"])
    args = {"to": "Harbor Team Chat", "text": "The flow.", "files": [{"path": str(c), "name": "flow.mp4"}]}
    said = asyncio.run(outcomes.send_message(args, m, req, confirmed=True))
    assert said.startswith(("Sent to", "Queued for")), said
    rows = m.store._db.execute("SELECT meta_json FROM outbox WHERE target LIKE ?", (f"%{GROUP[3:]}%",)).fetchall()
    assert json.loads(rows[-1]["meta_json"])["generated_videos"] == [str(c)]
    stray = tmp_path / "elsewhere.mp4"
    stray.write_bytes(b"x")
    said = asyncio.run(outcomes.send_message({**args, "files": [str(stray)]}, m, req, confirmed=True))
    assert "not a file fetched" in said


# --- the conversation holds its files ------------------------------------------------------------------------

def test_a_reference_with_no_reply_resolves_from_the_conversation(tmp_path, _generated):
    m, _ = make_manager(tmp_path)
    c = clip(_generated)
    row = sent_row(m, "owner", TG, "The checkout flow.", meta={"generated_videos": [str(c)]}, ago=120)
    s = owner_session(m)
    rec = convrecord.build(s, "send the video you just sent to the team too")
    assert [f["path"] for f in rec.files_of(f"S{row}")] == [str(c)]
    assert "files: clip" in rec.render() and str(c) not in rec.render()        # a reference, not a path


# --- never silent ------------------------------------------------------------------------------------------

def test_his_run_says_one_working_line_and_one_progress_line_and_a_group_hears_neither(tmp_path, monkeypatch):
    m, sent = make_manager(tmp_path)
    monkeypatch.setenv("GATE_SLOW_ACK_AFTER_S", "0.05")
    monkeypatch.setattr(type(m), "PROGRESS_AFTER_S", 0.15)
    s = owner_session(m)
    s.reply_meta["_inbox_arrived_at"] = time.time()
    req = m.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Owner",
                                         mode="telegram", subject="", original_message="look into the deploys",
                                         summary="Check the blocked deploys", scopes=["web"], prompt="p", task_id=m.store.create_task("deploy check")["id"],
                                         state="running")

    async def go():
        t = asyncio.create_task(m._ack_if_slow(s, req))
        await asyncio.sleep(0.4)
        t.cancel()
        again = asyncio.create_task(m._ack_if_slow(s, req))       # a resumed run says neither again
        await asyncio.sleep(0.4)
        again.cancel()
    asyncio.run(go())
    lines = [t for _, t, *_ in sent]
    assert lines[0].startswith("On it: ") and "deploys" in lines[0]
    assert lines[1].startswith("Still on ") and len(lines) == 2
    sent.clear()
    g = m.get(GROUP)
    g.mode = "telegram"
    g.reply_meta = {"sender": f"telegram:{OWNER_TG}", "telegram_user_id": OWNER_TG, "telegram_chat_id": GROUP[3:],
                    "conversation_kind": "group", "group_title": "Harbor Team Chat"}
    greq = m.store.create_request(chat_id=GROUP, sender=f"telegram:{OWNER_TG}", sender_name="Owner",
                                          mode="telegram", subject="", original_message="check the deploys",
                                          summary="Check the deploys", scopes=["web"], prompt="p", state="running", task_id=m.store.create_task("deploy check")["id"])

    async def go_group():
        t = asyncio.create_task(m._ack_if_slow(g, greq))
        await asyncio.sleep(0.4)
        t.cancel()
    asyncio.run(go_group())
    assert sent == []


def test_work_that_names_where_to_send_a_held_file_is_a_forward_and_an_album_item_keeps_its_own_words(
        tmp_path, _generated, model, monkeypatch):
    monkeypatch.setenv("ASKS_CHANNEL", "start")
    from inkbox_claude import telegram
    monkeypatch.setattr(telegram, "enabled", lambda: True)
    m, sent = make_manager(tmp_path)
    group(m)
    c, p = clip(_generated), photo(_generated)
    sent_row(m, "owner", TG, "the flow\nafter", pid=f"tg:{OWNER_TG}:700",
             meta={"proof_album": [{"path": str(c), "kind": "clip", "caption": "the flow"},
                                   {"path": str(p), "kind": "photo", "caption": "after"}]})
    model["answer"] = decision(wants="work", forward={"to": "Harbor Team Chat on Telegram", "words": ""},
                               reads=["stored_files"], name="Send the flow clip to the team chat")

    async def go():
        s = owner_session(m)
        await s.handle_inbound("send this to the team chat", "telegram", reply_meta(s, f"tg:{OWNER_TG}:700"))
        await asyncio.sleep(0.2)
    asyncio.run(go())
    assert m.executor.ran == []
    req = m.store.get_request(int([meta for *_, meta in sent if meta.get("ask_request_id")][0]["ask_request_id"]))
    args = req.status["confirm"]["args"]
    assert args["to"] == "Harbor Team Chat" and args["text"] == "the flow"
    assert [f["path"] for f in args["files"]] == [str(c)]


def test_his_instruction_is_never_the_words_sent_and_words_he_wrote_are():
    body = "--- THE MESSAGE THIS REPLIES TO: Bot, Tue 21:51 ---\n(a clip)\nThe flow.\n--- END OF THE REPLIED-TO MESSAGE; " \
           "the request below is about it ---\nsend this to the team with: first cut, feedback welcome"
    assert understand._given_words("send the video", body) == ""
    assert understand._given_words("something he never wrote", body) == ""
    assert understand._given_words("first cut, feedback welcome", body) == "first cut, feedback welcome"

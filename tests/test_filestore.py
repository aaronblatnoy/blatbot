"""Blatbot's file store (inkbox_claude/filestore.py) and the stored-file tools over it.

Every channel's attachments are kept and indexed, a failed download is recorded as missed (never
dropped), anyone but Aaron sees only the files of the chat they asked in, and a post goes only to
the asking chat. Throwaway folders only; every download and send is stubbed."""

from __future__ import annotations

import asyncio
import json
import os
import types
from types import SimpleNamespace

import pytest

from inkbox_claude import chatfiles, filestore, gateway, media
from inkbox_claude.config import BridgeConfig
from inkbox_claude.gate import ledgerfiles


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_LEDGER", raising=False)
    monkeypatch.delenv("LEDGER_FILES", raising=False)
    monkeypatch.delenv("FILE_STORE", raising=False)
    monkeypatch.setenv("FILE_STORE_DIR", str(tmp_path / "files"))
    monkeypatch.setenv("INKBOX_CLAUDE_MEDIA_DIR", str(tmp_path / "media"))
    monkeypatch.setattr(chatfiles, "MEDIA_DIR", tmp_path / "media" / "telegram")
    monkeypatch.setattr(media, "RETRY_DELAYS", (0.0, 0.0))
    return tmp_path


def _file(path, data=b"hello"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return str(path)


# -- download reliability ------------------------------------------------------------------------

class _Resp:
    def __init__(self, status, data=b""):
        self.status, self._data = status, data

    async def read(self):
        return self._data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _fake_aiohttp(monkeypatch, plan):
    calls = []

    class Session:
        def __init__(self, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def get(self, url):
            calls.append(url)
            step = plan[url].pop(0)
            if isinstance(step, Exception):
                raise step
            return _Resp(*step)

    monkeypatch.setattr(media, "aiohttp", SimpleNamespace(ClientSession=Session, ClientTimeout=lambda total: None))
    return calls


def test_download_retries_then_saves_and_a_final_failure_is_reported_not_dropped(store, monkeypatch):
    calls = _fake_aiohttp(monkeypatch, {
        "https://x/a.pdf": [(503,), TimeoutError("slow"), (200, b"%PDF ok")],
        "https://x/b.png": [(500,), (502,), (504,)],
        "https://x/c.png": [(404,)],
    })
    out = asyncio.run(media.download_media([
        {"url": "https://x/a.pdf", "content_type": "application/pdf", "filename": "lease.pdf"},
        {"url": "https://x/b.png", "content_type": "image/png"},
        {"url": "https://x/c.png", "content_type": "image/png"},
    ], prefix="imsg-m1"))
    assert calls.count("https://x/a.pdf") == 3 and calls.count("https://x/b.png") == 3
    assert calls.count("https://x/c.png") == 1                      # a 404 is not retried
    assert open(out[0]["path"], "rb").read() == b"%PDF ok" and out[0]["filename"] == "lease.pdf"
    assert out[1]["missed"] and "HTTP 504" in out[1]["reason"]
    assert out[2]["missed"] and "HTTP 404" in out[2]["reason"]
    note = media.inbound_media_note(out)
    assert out[0]["path"] in note and "2 attachment(s) were sent but could not be downloaded" in note
    assert not any(n.endswith(".tmp") for n in os.listdir(store / "media"))


# -- Inkbox channels: iMessage, SMS, email, WhatsApp --------------------------------------------------

class _Sessions:
    def __init__(self):
        self.by_id = {}

    def get(self, chat_id):
        return self.by_id.setdefault(chat_id, SimpleNamespace(
            inbound=[], handle_inbound=None, reply_meta={}, mode=""))


def _gw(monkeypatch, saved):
    async def fake_download(items, *, prefix):
        return saved

    def json_response(payload):
        return types.SimpleNamespace(text=json.dumps(payload), payload=payload)

    monkeypatch.setattr(gateway, "web", types.SimpleNamespace(json_response=json_response))
    monkeypatch.setattr(gateway, "download_media", fake_download)
    gw = gateway.InkboxGateway(BridgeConfig(require_signature=False, allow_all_users=True))
    got = []

    class S:
        reply_meta, mode = {}, ""

        async def handle_inbound(self, text, mode, meta):
            got.append((text, mode, meta))

    gw.sessions = SimpleNamespace(get=lambda chat_id: S())
    gw._got = got
    return gw


def test_imessage_attachments_are_indexed_with_chat_and_sender_and_a_miss_is_recorded(store, monkeypatch):
    pdf = _file(store / "media" / "imsg-i1-0.pdf", b"%PDF lease")
    gw = _gw(monkeypatch, [{"path": pdf, "content_type": "application/pdf"},
                           {"missed": True, "reason": "HTTP 500", "content_type": "image/png", "filename": ""}])
    env = {"data": {"message": {"id": "i1", "direction": "inbound", "remote_number": "+15551112222",
                                "content": "the lease", "media": [{"url": "u1"}, {"url": "u2"}]}}}
    asyncio.run(gw._on_imessage_received(env))
    idx = filestore.load_index()
    assert len(idx) == 1
    stored, ent = next(iter(idx.items()))
    assert ent["channel"] == "imessage" and ent["chat_id"] == "+15551112222"
    assert ent["sender"] == "+15551112222" and ent["original_name"] == "document.pdf"
    assert ent["path"] == os.path.realpath(pdf) and ent["message_id"] == "i1"
    assert "i1" not in stored                           # a stored name never carries the message id
    assert os.path.exists(pdf)                          # indexed where it is, never moved
    missed = filestore.missed()
    assert len(missed) == 1 and missed[0]["channel"] == "imessage" and missed[0]["reason"] == "HTTP 500"
    assert "could not be downloaded" in gw._got[0][0]


def test_sms_and_whatsapp_attachments_are_indexed(store, monkeypatch):
    jpg = _file(store / "media" / "sms-t1-0.jpg", b"jpg-bytes")
    gw = _gw(monkeypatch, [{"path": jpg, "content_type": "image/jpeg"}])
    asyncio.run(gw._on_text_received({"data": {"text_message": {
        "id": "t1", "direction": "inbound", "remote_phone_number": "+15550001111", "text": "",
        "media": [{"url": "u", "content_type": "image/jpeg"}]}}}))
    ents = list(filestore.load_index().values())
    assert [(e["channel"], e["chat_id"], e["original_name"]) for e in ents] == [("sms", "+15550001111", "photo.jpg")]

    from inkbox_claude import whatsapp
    wa = _file(store / "media" / "whatsapp-w1-0.ogg", b"OggS")
    gw2 = _gw(monkeypatch, [{"path": wa, "content_type": "audio/ogg"}])
    gw2._identity = SimpleNamespace(id="ag1", whatsapp_enabled=True,
                                    get_whatsapp_media=lambda mid: {"status": "ready", "url": "https://w/1",
                                                                    "content_type": "audio/ogg"})
    msg = {"id": "w1", "conversation_id": "c1", "direction": "inbound", "agent_identity_id": "ag1",
           "participants": ["+15552223333"], "remote_number": "+15552223333", "sender_number": "+15552223333",
           "local_number": "+15550000000", "content": "", "media": [{"id": "m1"}, {"id": "m2", "status": "unavailable"}]}
    monkeypatch.setattr(whatsapp, "sender_of", lambda m: "+15552223333", raising=False)
    asyncio.run(whatsapp.with_media(gw2, msg, ""))
    gw2._keep_files("whatsapp-w1", channel="whatsapp", chat_id="whatsapp:c1", sender="+15552223333", chat="WhatsApp")
    wa_ents = [e for e in filestore.load_index().values() if e["channel"] == "whatsapp"]
    assert len(wa_ents) == 1 and wa_ents[0]["original_name"] == "audio.ogg"
    assert any(m["channel"] == "whatsapp" and "unavailable" in m["reason"] for m in filestore.missed())


def test_email_attachment_list_failure_is_a_recorded_miss(store, monkeypatch):
    gw = _gw(monkeypatch, [])
    gw._identity = SimpleNamespace(email_address="bot@x", get_message=lambda mid: (_ for _ in ()).throw(RuntimeError("down")))
    saved = asyncio.run(gw._fetch_mail_attachments({"id": "e1"}))
    assert saved and saved[0]["missed"]
    gw._stash_files("mail-e1", saved)
    gw._keep_files("mail-e1", channel="email", chat_id="a@b.c", sender="a@b.c", chat="email: Lease")
    assert filestore.missed()[0]["channel"] == "email" and "attachment list" in filestore.missed()[0]["reason"]


def test_the_same_file_twice_in_one_chat_is_indexed_once(store):
    p = _file(store / "media" / "imsg-a-0.png", b"same")
    q = _file(store / "media" / "imsg-b-0.png", b"same")
    a = filestore.add(path=p, original_name="photo.png", channel="imessage", chat_id="c1")
    b = filestore.add(path=q, original_name="photo.png", channel="imessage", chat_id="c1")
    c = filestore.add(path=q, original_name="photo.png", channel="imessage", chat_id="c2")
    assert a == b and c != a and len(filestore.load_index()) == 2
    assert filestore.load_index()[a]["also_at"] == [os.path.realpath(q)]


def test_a_duplicate_copy_on_disk_is_counted_once_and_not_again_by_the_next_sweep(store):
    _file(store / "media" / "telegram" / "-1" / "A.jpg", b"same photo")
    _file(store / "media" / "telegram" / "-1" / "B.jpg", b"same photo")
    assert filestore.sweep()["indexed"] == 1
    assert filestore.sweep() == {"indexed": 0, "full": 0, "partial": 0, "already": 2}


def test_a_file_that_cannot_be_written_is_recorded_as_missed(store, monkeypatch):
    def boom(target, data):
        raise OSError("disk full")
    monkeypatch.setattr(filestore, "_write_bytes", boom)
    monkeypatch.setattr(filestore.time, "sleep", lambda s: None)
    assert filestore.keep_bytes(b"x", original_name="deck.pptx", channel="telegram", chat_id="tg:-1",
                                sender="Stanley") is None
    m = filestore.missed()
    assert len(m) == 1 and m[0]["original_name"] == "deck.pptx" and "disk full" in m[0]["reason"]
    assert filestore.load_index() == {}


# -- Telegram ----------------------------------------------------------------------------------------

def test_telegram_documents_photos_and_voice_notes_are_kept_and_a_failed_download_is_recorded(store, monkeypatch):
    from inkbox_claude import telegram
    blobs = {"DOC": b"quarterly plan text", "PH": b"\xff\xd8photo", "V": b"OggS voice"}
    tries = []

    async def download(fid):
        tries.append(fid)
        if fid == "BAD":
            raise RuntimeError("telegram down")
        return blobs[fid]

    async def no_sleep(s):
        return None

    monkeypatch.setattr(telegram, "download", download)
    monkeypatch.setattr(chatfiles.asyncio, "sleep", no_sleep)

    async def read_bytes(name, data):
        return "described"
    monkeypatch.setattr(chatfiles, "read_bytes", read_bytes)
    chatfiles._reads.clear()
    origin = {"sender": "Stanley Rabkin", "sender_id": "42", "chat": "FellowSIp of the Ring", "message_id": "9"}

    async def go():
        await chatfiles.read_media([{"kind": "file", "file_id": "DOC", "file_unique_id": "u1", "name": "plan.txt"},
                                    {"kind": "photo", "file_id": "PH", "file_unique_id": "u2", "name": "photo.jpg"},
                                    {"kind": "file", "file_id": "BAD", "file_unique_id": "u3", "name": "lost.pdf"}],
                                   "-100", 1765000000.0, origin)
        await chatfiles.keep_extra_media({"message": {"message_id": 10, "date": 1765000001,
                                                      "chat": {"id": -100, "type": "group", "title": "FellowSIp of the Ring"},
                                                      "from": {"id": 42, "first_name": "Stanley"},
                                                      "voice": {"file_id": "V", "file_size": 10, "mime_type": "audio/ogg"}}})
        await asyncio.sleep(0)
    asyncio.run(go())
    idx = filestore.load_index()
    by_name = {e["original_name"]: e for e in idx.values()}
    assert set(by_name) == {"plan.txt", "photo.jpg", "voice-10.ogg"}
    assert all(e["chat_id"] == "tg:-100" and e["channel"] == "telegram" for e in idx.values())
    assert by_name["plan.txt"]["sender"] == "Stanley Rabkin" and by_name["photo.jpg"]["path"].endswith(".jpg")
    assert tries.count("BAD") == chatfiles.DOWNLOAD_TRIES
    assert [m["original_name"] for m in filestore.missed()] == ["lost.pdf"]


# -- the sweep and the backfill -------------------------------------------------------------------

def test_sweep_indexes_every_received_file_once_and_never_moves_one(store):
    a = _file(store / "media" / "imsg-11111111-2222-3333-4444-555555555555-0.png", b"a")
    b = _file(store / "media" / "nyu-fall-2026-schedule.ics", b"BEGIN:VCALENDAR")
    c = _file(store / "media" / "telegram" / "-5275613007" / "AQAD.jpg", b"c")
    _file(store / "media" / "generated" / "out.png", b"made by blatbot")
    rows = {os.path.basename(a): {"chat_id": "owner", "sender": "Aaron Blatnoy", "at": 1765000000.0,
                                  "channel": "imessage"}}
    first = filestore.sweep(rows)
    assert first == {"indexed": 3, "full": 1, "partial": 2, "already": 0}
    assert filestore.sweep() == {"indexed": 0, "full": 0, "partial": 0, "already": 3}
    by_path = {e["path"]: e for e in filestore.load_index().values()}
    assert by_path[os.path.realpath(a)]["chat_id"] == "owner" and by_path[os.path.realpath(a)]["original_name"] == "photo.png"
    assert by_path[os.path.realpath(b)]["original_name"] == "nyu-fall-2026-schedule.ics"
    assert by_path[os.path.realpath(c)]["chat_id"] == "tg:-5275613007"
    assert all(os.path.exists(p) for p in (a, b, c))


def test_backfill_ties_files_to_their_messages(store):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "backfill_stored_files", os.path.join(os.path.dirname(__file__), "..", "scripts", "backfill_stored_files.py"))
    bf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bf)
    rows = [
        ("owner", "inbound", "imessage", 1765000000.0,
         "the lease\n[Attachments received — saved locally. Use the Read tool to view images/files:]\n"
         "- /home/aaron/.inkbox-claude/media/imsg-abc-0.pdf (application/pdf)"),
        ("tg:-5275613007", "inbound", "telegram", 1765000100.0,
         "[telegram group: FellowSIp of the Ring | from: Stanley Rabkin | your reply goes to the whole group]\n"
         "[photo, image file: /home/aaron/blatbot/media/telegram/-5275613007/AQAD.jpg\nautomatic description "
         "(a small local model; can be wrong, the image itself is what counts):\nA whiteboard with a plan\n]"),
        ("tg:-5275613007", "system", None, 1765000200.0, "Task #5 done: [photo, image file: /x/AQAD.jpg"),
    ]
    got = bf.rows_by_file(rows, owner_name="Aaron Blatnoy")
    assert got["imsg-abc-0.pdf"] == {"chat_id": "owner", "chat": "iMessage", "sender": "Aaron Blatnoy",
                                     "at": 1765000000.0, "channel": "imessage"}
    tg = got["AQAD.jpg"]
    assert tg["sender"] == "Stanley Rabkin" and tg["chat"] == "FellowSIp of the Ring"
    assert tg["text"] == "A whiteboard with a plan"


# -- who sees what, and where a post goes ------------------------------------------------------------

def _two_chats(store):
    a = filestore.add(path=_file(store / "media" / "a.pdf", b"budget plan for the gala"), original_name="gala-budget.pdf",
                      channel="imessage", chat_id="imessage:groupA", chat="iMessage group", sender="Dana")
    b = filestore.add(path=_file(store / "media" / "b.pdf", b"private lease terms"), original_name="lease.pdf",
                      channel="imessage", chat_id="owner", chat="iMessage", sender="Aaron Blatnoy")
    filestore.save_text(a, "budget plan for the gala")
    filestore.save_text(b, "private lease terms")
    return a, b


class _Mgr:
    def __init__(self):
        self.sent = []

    def _asked_by_owner(self, req):
        return req.sender == "owner"

    async def send(self, target, text, mode, meta, **kw):
        self.sent.append((target, text, mode, meta, kw))
        return None


def _req(chat, sender="+1555", schedule_id=None):
    return SimpleNamespace(id=3, chat_id=chat, sender=sender, mode="imessage", schedule_id=schedule_id, status={})


def _names(out):
    return [ln.split("stored_name: ", 1)[1] for ln in out.splitlines() if "stored_name: " in ln]


def test_aaron_sees_every_file_and_anyone_else_only_their_own_chat(store):
    a, b = _two_chats(store)
    m = _Mgr()
    assert set(_names(ledgerfiles.search({"query": ""}, m, _req("owner", sender="owner")))) == {a, b}
    # Aaron asking in the group still sees everything (judged from the verified sender, not the chat).
    assert set(_names(ledgerfiles.search({"query": "lease"}, m, _req("imessage:groupA", sender="owner")))) == {b}
    other = _req("imessage:groupA")
    assert _names(ledgerfiles.search({"query": ""}, m, other)) == [a]
    assert "No stored file matches" in ledgerfiles.search({"query": "lease"}, m, other)
    assert "No stored file by that name" in asyncio.run(ledgerfiles.read({"stored_name": b}, m, other))
    assert "No stored file by that name" in asyncio.run(ledgerfiles.read({"stored_name": "lease.pdf"}, m, other))
    assert "budget plan" in asyncio.run(ledgerfiles.read({"stored_name": a}, m, other))
    assert "No files were sent in this chat" in ledgerfiles.search({"query": ""}, m, _req("imessage:elsewhere"))
    assert _names(ledgerfiles.search({"query": ""}, None, None)) == []      # no request: nothing


def test_post_goes_only_to_the_asking_chat_under_the_original_name(store, monkeypatch):
    a, b = _two_chats(store)
    from inkbox_claude.gate import outcomes
    monkeypatch.setattr(outcomes, "_to_requester", lambda manager, req, surface: {
        "target": req.chat_id, "mode": "imessage", "meta": {"conversation_id": "groupA"}, "record": req.chat_id,
        "who": "the group chat", "requester": True})
    m = _Mgr()
    other = _req("imessage:groupA")
    out = asyncio.run(ledgerfiles.post({"stored_name": a, "chat_id": "owner"}, m, other))
    assert out.startswith("Posted gala-budget.pdf in this chat")
    (target, text, mode, meta, kw), = m.sent
    assert target == "imessage:groupA" and kw["chat_id"] == "imessage:groupA" and text == "gala-budget.pdf"
    assert [os.path.basename(p) for p in meta["generated_images"]] == ["gala-budget.pdf"]
    assert open(meta["generated_images"][0], "rb").read() == b"budget plan for the gala"
    # Someone else's file, a schedule, or no request: nothing is posted.
    assert "No stored file" in asyncio.run(ledgerfiles.post({"stored_name": b}, m, other))
    assert "nowhere to post" in asyncio.run(ledgerfiles.post({"stored_name": a}, m, _req("imessage:groupA", schedule_id=4)))
    assert "nowhere to post" in asyncio.run(ledgerfiles.post({"stored_name": a}, None, None))
    assert len(m.sent) == 1


def test_blatbot_gets_the_three_tools_and_gondroid_keeps_the_ledger(store, monkeypatch):
    assert ledgerfiles.registered() and not ledgerfiles.ledger_mode()
    from inkbox_claude.gate import jevagent, scopes
    assert ledgerfiles.SCOPE in scopes.SCOPES and ledgerfiles.SCOPE in scopes.DEFAULT_SCOPES
    assert set(ledgerfiles.TOOLS) <= set(jevagent.VIRTUAL_TOOLS)
    assert "iMessage" in ledgerfiles.SEARCH_DESCRIPTION and "iMessage" in ledgerfiles.guidance()
    monkeypatch.setenv("FILE_STORE", "0")
    assert not ledgerfiles.registered() and not filestore.enabled()
    monkeypatch.delenv("FILE_STORE")
    monkeypatch.setenv("TELEGRAM_LEDGER", "1")
    monkeypatch.setenv("LEDGER_FILES", "1")
    assert ledgerfiles.ledger_mode() and ledgerfiles.registered() and not filestore.enabled()
    assert ledgerfiles._visible(_Mgr(), _req("tg:-1")) is None             # the team's files are everyone's
    assert "team's Telegram chats" in ledgerfiles.guidance()

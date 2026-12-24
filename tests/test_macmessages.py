"""Blatbot reading the owner's Messages on his Mac, and sending one text only after his yes (2026-12-08). Synthetic chat.db and Contacts fixtures only: nothing here opens a real Messages or
AddressBook database, and nothing is ever sent (osascript is replaced in every send test)."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from inkbox_claude.gate import ccsend, hosttools, jevagent, macmessages, permhook
from tests.test_prepare import check as prepare_check, make_request as prepare_request, manager  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
SEND = "mcp__host__imessage_send"
READ = "mcp__host__mac_messages"

HEAD = (b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject\x00"
        b"\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+")
TAIL = b"\x86\x84\x02iI\x01\x05\x92\x84\x84\x84\x0cNSDictionary\x00"


def body(text: str, width: int = 0) -> bytes:
    raw = text.encode("utf-8")
    n = len(raw)
    if width == 4 or n >= 0x10000:
        size = b"\x82" + n.to_bytes(4, "little")
    elif width == 2 or n >= 0x80:
        size = b"\x81" + n.to_bytes(2, "little")
    else:
        size = bytes([n])
    return HEAD + size + raw + TAIL


def ns(iso: str) -> int:
    return macmessages.to_apple(datetime.fromisoformat(iso).replace(tzinfo=timezone.utc).timestamp())


# ---------------------------------------------------------------------------
# decoding
# ---------------------------------------------------------------------------

def test_attributed_body_short_long_wide_and_undecodable():
    assert macmessages.decode_attributed_body(body("See you at the usual place")) == "See you at the usual place"
    long = "word " * 80
    assert macmessages.decode_attributed_body(body(long)) == long
    assert macmessages.decode_attributed_body(body("café ☕", width=2)) == "café ☕"
    assert macmessages.decode_attributed_body(body("wide", width=4)) == "wide"
    assert macmessages.decode_attributed_body(None) is None
    assert macmessages.decode_attributed_body(b"no class here") is None
    assert macmessages.decode_attributed_body(HEAD + b"\x81\xff\x7f" + b"short") is None        # length past the end
    assert macmessages.decode_attributed_body(HEAD + b"\x04" + b"\xff\xfe\xfd\xfc" + TAIL) is None  # not UTF-8
    assert macmessages.decode_attributed_body(HEAD + b"\x03" + b"a\x01b" + TAIL) is None        # control bytes


def test_apple_dates_in_nanoseconds_and_seconds():
    unix = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc).timestamp()
    assert macmessages.apple_time(macmessages.to_apple(unix)) == pytest.approx(unix)
    assert macmessages.apple_time(unix - macmessages.APPLE_EPOCH) == pytest.approx(unix)   # an old row in seconds
    assert macmessages.apple_time(0) is None and macmessages.apple_time(None) is None


# ---------------------------------------------------------------------------
# fixtures: a chat.db and a Contacts database with the real table and column names
# ---------------------------------------------------------------------------

def build_chat_db(path: Path) -> None:
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT, service TEXT);
        CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, guid TEXT, style INTEGER, chat_identifier TEXT,
                           service_name TEXT, display_name TEXT);
        CREATE TABLE message (ROWID INTEGER PRIMARY KEY, guid TEXT, text TEXT, attributedBody BLOB, handle_id INTEGER,
                              service TEXT, date INTEGER, is_from_me INTEGER, cache_has_attachments INTEGER,
                              item_type INTEGER DEFAULT 0, associated_message_type INTEGER DEFAULT 0);
        CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER, message_date INTEGER);
        CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER);
        CREATE TABLE attachment (ROWID INTEGER PRIMARY KEY, filename TEXT, transfer_name TEXT);
        CREATE TABLE message_attachment_join (message_id INTEGER, attachment_id INTEGER);
    """)
    handles = [(1, "+12125550142"), (2, "riley@example.org"), (3, "+13055550199"), (4, "+16465550111"),
               (6, "+19175550101"), (7, "+19175550102")]
    db.executemany("INSERT INTO handle(ROWID, id, service) VALUES (?, ?, 'iMessage')", handles)
    chats = [(1, "iMessage;-;+12125550142", 45, "+12125550142", "iMessage", ""),
             (2, "SMS;-;+12125550142", 45, "+12125550142", "SMS", ""),
             (3, "iMessage;+;chat100001", 43, "chat100001", "iMessage", "Weekend Crew"),
             (4, "iMessage;-;+13055550199", 45, "+13055550199", "iMessage", ""),
             (5, "iMessage;-;+16465550111", 45, "+16465550111", "iMessage", ""),
             (6, "iMessage;-;+19175550101", 45, "+19175550101", "iMessage", ""),
             (7, "iMessage;-;+19175550102", 45, "+19175550102", "iMessage", "")]
    db.executemany("INSERT INTO chat VALUES (?, ?, ?, ?, ?, ?)", chats)
    db.executemany("INSERT INTO chat_handle_join VALUES (?, ?)",
                   [(1, 1), (2, 1), (3, 1), (3, 2), (4, 3), (5, 4), (6, 6), (7, 7)])
    msgs = [
        # id, chat, text, body, handle, date, mine, attach, assoc
        (1, 1, "Are we still on for dinner Friday?", None, 1, ns("2026-12-01T18:00:00"), 0, 0, 0),
        (2, 1, "Yes, 7pm works.", None, 0, ns("2026-12-01T18:05:00"), 1, 0, 0),
        (3, 1, None, body("See you at the usual place"), 1, ns("2026-12-01T18:06:00"), 0, 0, 0),
        (4, 1, "Bring my patient chart from the clinic", None, 1, ns("2026-12-01T18:07:00"), 0, 0, 0),
        (5, 1, "Loved “Yes, 7pm works.”", None, 1, ns("2026-12-01T18:08:00"), 0, 0, 2000),
        (6, 2, "old sms hello", None, 1, ns("2015-06-01T12:00:00") // 10**9, 0, 0, 0),
        (7, 3, "Who is bringing snacks for dinner?", None, 2, ns("2026-12-02T09:00:00"), 0, 1, 0),
        (8, 4, "dinner and the secret plan", None, 3, ns("2026-12-03T09:00:00"), 0, 0, 0),
        (9, 5, "dinner plans nobody should see", None, 4, ns("2026-12-03T10:00:00"), 0, 0, 0),
        (10, 6, "hi from Jordan L", None, 6, ns("2026-11-20T10:00:00"), 0, 0, 0),
        (11, 7, "hi from Jordan P", None, 7, ns("2026-11-21T10:00:00"), 0, 0, 0),
    ]
    for mid, chat, text, blob, hid, date, mine, att, assoc in msgs:
        db.execute("INSERT INTO message(ROWID, guid, text, attributedBody, handle_id, service, date, is_from_me, "
                   "cache_has_attachments, associated_message_type) VALUES (?, ?, ?, ?, ?, 'iMessage', ?, ?, ?, ?)",
                   (mid, f"m{mid}", text, blob, hid, date, mine, att, assoc))
        db.execute("INSERT INTO chat_message_join VALUES (?, ?, ?)", (chat, mid, date))
    db.execute("INSERT INTO attachment VALUES (1, '~/Library/Messages/Attachments/aa/snacks.jpg', 'snacks.jpg')")
    db.execute("INSERT INTO message_attachment_join VALUES (7, 1)")
    db.commit()
    db.close()


def build_contacts(path: Path) -> None:
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE ZABCDRECORD (Z_PK INTEGER PRIMARY KEY, ZFIRSTNAME TEXT, ZLASTNAME TEXT, ZORGANIZATION TEXT,
                                  ZNICKNAME TEXT);
        CREATE TABLE ZABCDPHONENUMBER (Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER, ZFULLNUMBER TEXT);
        CREATE TABLE ZABCDEMAILADDRESS (Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER, ZADDRESS TEXT);
    """)
    db.executemany("INSERT INTO ZABCDRECORD VALUES (?, ?, ?, ?, ?)", [
        (1, "Dana", "Whitfield", None, None), (2, "Riley", "Moss", None, None),
        (3, "Sam", "Patient Intake", None, None), (4, "Jordan", "Lee", None, None),
        (5, "Jordan", "Park", None, None)])
    db.executemany("INSERT INTO ZABCDPHONENUMBER(ZOWNER, ZFULLNUMBER) VALUES (?, ?)", [
        (1, "(212) 555-0142"), (3, "+1 305-555-0199"), (4, "917.555.0101"), (5, "1 917 555 0102")])
    db.execute("INSERT INTO ZABCDEMAILADDRESS(ZOWNER, ZADDRESS) VALUES (2, 'Riley@Example.org')")
    db.commit()
    db.close()


@pytest.fixture
def mac(tmp_path, monkeypatch):
    home = tmp_path / "home"
    link = home / ".local" / "share" / "blatbot-ccsend"
    link.mkdir(parents=True)
    (link / "messages.on").touch()
    (link / "deny.txt").write_text("# kept private\n+1 646 555 0111\n")
    monkeypatch.setenv("HOME", str(home))
    build_chat_db(tmp_path / "chat.db")
    build_contacts(tmp_path / "ab" / "Sources" / "A1" / "AddressBook-v22.abcddb")
    monkeypatch.setenv("BLATBOT_MESSAGES_DB", str(tmp_path / "chat.db"))
    monkeypatch.setenv("BLATBOT_CONTACTS_GLOB", str(tmp_path / "ab" / "Sources" / "*" / "AddressBook-v22.abcddb"))
    monkeypatch.delenv("OWNER_FIRST_NAME", raising=False)
    return home


def run(op, **args):
    return macmessages.handle({"op": op, "args": args})


# ---------------------------------------------------------------------------
# the Mac side
# ---------------------------------------------------------------------------

def test_chats_lists_recent_with_names_and_merges_one_persons_threads(mac):
    out = run("chats")
    assert out["ok"]
    text = out["text"]
    assert "Weekend Crew" in text and "Dana Whitfield" in text and "Riley Moss" in text
    assert text.index("Weekend Crew") < text.index("- Dana Whitfield")       # most recent first
    assert "iMessage/SMS" in text                                              # her iMessage and SMS threads, one chat
    assert "snacks" in text and "Jordan Lee" in text
    assert "Patient" not in text and "secret plan" not in text and "555-0199" not in text   # PHI participant
    assert "0111" not in text and "nobody should see" not in text                         # deny.txt
    assert "4 most recent" in text or text.startswith("5 most recent")
    assert run("chats", limit=1)["text"].startswith("1 most recent")


def test_read_one_chat_by_name_handle_or_email(mac):
    out = run("read", chat="Dana Whitfield")
    assert out["ok"]
    lines = out["text"].splitlines()
    body_lines = [ln for ln in lines if ln.startswith("[")]
    assert [ln.split("] ", 1)[1] for ln in body_lines] == [
        "Dana Whitfield: old sms hello", "Dana Whitfield: Are we still on for dinner Friday?", "Robin: Yes, 7pm works.",
        "Dana Whitfield: See you at the usual place", "Dana Whitfield: [withheld]"]
    assert "Loved" not in out["text"]                                         # tapbacks are not messages
    assert run("read", chat="(212) 555 0142")["text"] == out["text"]          # last 10 digits
    group = run("read", chat="weekend crew")["text"]
    assert "Riley Moss: Who is bringing snacks for dinner?" in group and "attachments: snacks.jpg" in group
    assert "Riley Moss (riley@example.org)" in group                          # email matched case-insensitively
    page = run("read", chat="Dana Whitfield", limit=2)["text"]
    assert "Robin:" not in page and "older messages: call again with before=" in page
    before = page.rsplit("before=", 1)[1].rstrip(")")
    older = run("read", chat="Dana Whitfield", before=before)["text"]
    assert "Yes, 7pm works." in older and "[withheld]" not in older


def test_ambiguous_name_lists_candidates(mac):
    out = run("read", chat="Jordan")
    assert out["ok"] and out["text"].startswith("More than one chat matches")
    assert "Jordan Lee" in out["text"] and "Jordan Park" in out["text"] and "hi from" not in out["text"]
    assert run("read", chat="+19175550102")["text"].count("hi from Jordan P") == 1


def test_search_is_case_insensitive_newest_first_and_skips_hidden_chats(mac):
    out = run("search", query="DINNER")
    assert out["ok"]
    text = out["text"]
    assert text.startswith("2 message(s)")
    assert text.index("snacks") < text.index("Friday")
    assert "secret plan" not in text and "nobody should see" not in text
    assert run("search", query="usual place")["text"].startswith("1 message(s)")      # attributedBody-only text
    assert run("search", query="dinner", chat="Dana Whitfield")["text"].startswith("1 message(s)")
    assert run("search", query="dinner", since="2026-12-02")["text"].startswith("1 message(s)")
    assert "patient" not in run("search", query="chart")["text"].lower().split("containing")[1]


def test_contact_lookup_both_ways(mac):
    assert "Dana Whitfield: (212) 555-0142" in run("contact", query="dana")["text"]
    assert run("contact", query="212-555-0142")["text"] == "212-555-0142 is Dana Whitfield."
    assert run("contact", query="riley@example.org")["text"] == "riley@example.org is Riley Moss."
    assert "No contact" in run("contact", query="Sam")["text"]          # PHI-named contact never shown
    assert "No contact" in run("contact", query="+13055550199")["text"]


def test_a_hidden_chat_cannot_be_read_or_sent_to(mac, monkeypatch):
    calls = []
    monkeypatch.setattr(macmessages.subprocess, "run", lambda *a, **k: calls.append(a) or SimpleNamespace(returncode=0, stderr=""))
    for chat in ("Sam Patient Intake", "+13055550199", "+16465550111"):
        assert not run("read", chat=chat)["ok"]
        out = macmessages.handle({"op": "send", "args": {"chat": chat, "text": "hello"}, "confirmed": True})
        assert not out["ok"]
    assert calls == []


def test_switched_off_and_blocked_database(mac, tmp_path, monkeypatch):
    (mac / ".local" / "share" / "blatbot-ccsend" / "messages.on").unlink()
    out = run("chats")
    assert not out["ok"] and "switched off" in out["reason"]
    (mac / ".local" / "share" / "blatbot-ccsend" / "messages.on").touch()
    monkeypatch.setenv("BLATBOT_MESSAGES_DB", str(tmp_path / "missing" / "chat.db"))
    assert "Full Disk Access" in run("chats")["reason"]


def test_send_needs_confirmed_and_passes_text_only_as_an_argument(mac, monkeypatch):
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="sent", stderr="")
    monkeypatch.setattr(macmessages.subprocess, "run", fake_run)
    text = 'Running 10 min late "sorry" & see you soon'
    out = macmessages.handle({"op": "send", "args": {"chat": "Dana Whitfield", "text": text}})
    assert not out["ok"] and calls == []
    out = macmessages.handle({"op": "send", "args": {"chat": "Dana Whitfield", "text": text}, "confirmed": "yes"})
    assert not out["ok"] and calls == []
    out = macmessages.handle({"op": "send", "args": {"chat": "Dana Whitfield", "text": text}, "confirmed": True})
    assert not out["ok"] and "idempotency key" in out["reason"] and calls == []
    out = macmessages.handle({"op": "send", "args": {"chat": "Dana Whitfield", "text": text, "key": "k1"},
                              "confirmed": True})
    assert out["ok"] and out["text"] == "Sent to Dana Whitfield."
    argv = calls[0]
    assert argv[:3] == ["osascript", "-e", macmessages.SEND_SCRIPT] and argv[3] == text
    assert text not in macmessages.SEND_SCRIPT and "on run argv" in macmessages.SEND_SCRIPT
    assert argv[4] == "iMessage;-;+12125550142" and argv[5] == "+12125550142"


def test_ambiguous_send_sends_nothing(mac, monkeypatch):
    run_mock = Mock()
    monkeypatch.setattr(macmessages.subprocess, "run", run_mock)
    out = macmessages.handle({"op": "send", "args": {"chat": "Jordan", "text": "hi", "key": "k"}, "confirmed": True})
    assert not out["ok"] and "More than one chat" in out["reason"] and "Jordan Park" in out["reason"]
    run_mock.assert_not_called()


def test_a_request_and_a_confirmed_send_ride_the_mac_link(tmp_path, monkeypatch, mac):
    monkeypatch.setenv("CCSESSIONS_DIR", str(tmp_path / "state"))
    ccsend.heartbeat_file().parent.mkdir(parents=True, exist_ok=True)
    ccsend.heartbeat_file().touch()
    seen = []
    monkeypatch.setattr(macmessages.subprocess, "run", lambda argv, **k: SimpleNamespace(returncode=0, stderr=""))

    def fake_mac(count):
        done = 0
        for _ in range(400):
            for p in ccsend._qdir("pending").glob("*.json"):
                req = json.loads(p.read_text())
                p.unlink()
                seen.append(req)
                ccsend._write_json(ccsend._qdir("results") / f"{req['id']}.json", macmessages.handle(req))
                done += 1
                if done == count:
                    return
            threading.Event().wait(0.02)

    t = threading.Thread(target=fake_mac, args=(2,))
    t.start()
    text = macmessages.report({"action": "read", "chat": "Weekend Crew"})
    sent = macmessages.send({"chat": "Dana Whitfield", "text": "On my way"}, True)
    t.join()
    assert text.startswith(macmessages.HEADER) and text.endswith(macmessages.FOOTER) and "snacks" in text
    assert sent == "Sent to Dana Whitfield."
    assert seen[0]["kind"] == "apple" and "confirmed" not in seen[0]
    assert seen[1]["kind"] == "apple" and seen[1]["op"] == "send" and seen[1]["confirmed"] is True
    assert macmessages.send({"chat": "Dana Whitfield", "text": "x"}, False).startswith("ERROR: Not sent")


def test_mac_not_connected_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("CCSESSIONS_DIR", str(tmp_path / "state2"))
    assert "not connected" in macmessages.report({"action": "chats"})


# ---------------------------------------------------------------------------
# the gateway side
# ---------------------------------------------------------------------------

@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    monkeypatch.setenv("MAC_MESSAGES_ENABLED", "1")


def test_switch_is_blatbot_only_and_off_by_default(monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    monkeypatch.delenv("MAC_MESSAGES_ENABLED", raising=False)
    assert not hosttools.mac_messages_enabled()
    monkeypatch.setenv("MAC_MESSAGES_ENABLED", "1")
    assert hosttools.mac_messages_enabled()
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "0")
    assert not hosttools.mac_messages_enabled()
    from inkbox_claude import profile
    blat = profile.read(str(ROOT / "deploy" / "instances" / "blatbot.yaml"))
    gond = profile.read(str(ROOT / "deploy" / "instances" / "sidekick.yaml"))
    assert str(blat["env"]["MAC_MESSAGES_ENABLED"]) == "1" and str(gond["env"]["MAC_MESSAGES_ENABLED"]) == "0"


@pytest.mark.parametrize("sessions,messages,registered", [("1", "1", True), ("0", "1", False), ("1", "0", False)])
def test_tools_are_registered_only_where_switched_on(sessions, messages, registered):
    env = {**os.environ, "CLAUDE_SESSIONS_ENABLED": sessions, "MAC_MESSAGES_ENABLED": messages}
    env.pop("INSTANCE_PROFILE", None)
    out = subprocess.run([sys.executable, "-c", "from inkbox_claude.gate import jevagent as j; "
                          "print(int('mcp__host__mac_messages' in j.VIRTUAL_TOOLS), int('mcp__host__imessage_send' in j.VIRTUAL_TOOLS))"],
                         cwd=ROOT, env=env, capture_output=True, text=True, check=True).stdout.split()
    assert out == (["1", "1"] if registered else ["0", "0"])


def test_only_the_commander(switched_on):
    assert asyncio.run(hosttools.mac_messages({"action": "chats"}, False)) == hosttools.MAC_MESSAGES_REFUSAL
    req = SimpleNamespace(status={}, schedule_id=None, scopes=["mac_messages_read", "imessage_write"],
                          sender="someone@example.org", chat_id="group-1")
    for tool in (READ, SEND):
        decision, _, kind = permhook.decide(req, tool, {"chat": "Dana", "text": "hi"}, [READ, SEND], from_owner=False,
                                            protected=[], manager=None, confirm_sends=False, owner_handle=lambda *a: False)
        assert (decision, kind) == ("deny", "commander_only")
    decision, _, _ = permhook.decide(req, READ, {"action": "chats"}, [READ], from_owner=True, protected=[],
                                     manager=None, confirm_sends=False, owner_handle=lambda *a: False)
    assert decision == "allow"


@pytest.mark.parametrize("confirm_sends", [False, True])
def test_send_is_always_held_in_a_normal_run(switched_on, confirm_sends):
    req = SimpleNamespace(status={}, schedule_id=None, scopes=["imessage_write"], sender="owner", chat_id="owner")
    decision, reason, kind = permhook.decide(req, SEND, {"chat": "Dana Whitfield", "text": "hi"}, [SEND],
                                             from_owner=True, protected=[], manager=None,
                                             confirm_sends=confirm_sends, owner_handle=lambda *a: False)
    assert (decision, kind) == ("defer", "send") and "Dana Whitfield" in reason


def test_send_is_held_in_a_prepared_run_and_reads_are_refused_there(manager, switched_on):  # noqa: F811
    req, _ = prepare_request(manager)
    assert prepare_check(manager, req, READ, {"action": "chats"})[0] == "deny"
    args = {"chat": "Dana Whitfield", "text": "Yes, Friday works."}
    decision, reason, _ = prepare_check(manager, req, SEND, args)
    assert decision == "deny" and reason.startswith("Held for Robin's yes.")
    assert manager.store.get_request(req.id).status["prepare"]["held"] == {"tool": SEND, "args": args}


def test_reads_are_not_sends_and_the_send_is_a_write():
    assert not jevagent.is_outbound_message(READ, {"chat": "Dana"})
    assert jevagent.is_outbound_message(SEND, {"chat": "Dana"}) and jevagent.is_write_tool(SEND)
    from inkbox_claude.gate import prepare
    assert not prepare.is_read(SEND, {"chat": "Dana", "text": "hi"})


def test_a_run_never_sends_only_the_confirm_path_does(switched_on, monkeypatch):
    fake = Mock(return_value="Sent to Dana Whitfield.")
    monkeypatch.setattr(macmessages, "send", fake)

    async def go():
        async with jevagent.ToolBox(None, {}, is_commander=True) as box:
            out = await box.call(SEND, {"chat": "Dana Whitfield", "text": "hi"})
        assert out.startswith("ERROR: Not sent")
        fake.assert_not_called()
        agent = jevagent.JevAgent(inkbox_server=None, router=None, mcp_config={})
        monkeypatch.setattr(jevagent, "mcp_config_from_claude_json", lambda: {})
        result = await agent.perform(SEND, {"chat": "Dana Whitfield", "text": "hi"})
        assert result["ok"] and result["wrote"]
        assert fake.call_count == 1
        assert fake.call_args.args[:2] == ({"chat": "Dana Whitfield", "text": "hi"}, True)
    asyncio.run(go())


def test_the_resumed_call_sends_once_and_only_the_approved_words():
    args = {"chat": "Dana Whitfield", "text": "hi"}
    status = {"deferred": {"id": "tu-1", "name": SEND, "input": dict(args), "kind": "send"},
              "deferred_decision": {"id": "tu-1", "allow": True}}
    req = SimpleNamespace(id=9101, status=status)
    assert not hosttools.imessage_send_approved(req, {**args, "text": "something else"})
    assert hosttools.imessage_send_approved(req, args)
    assert not hosttools.imessage_send_approved(req, args)            # exactly once
    no = SimpleNamespace(id=9102, status={**status, "deferred_decision": {"id": "tu-1", "allow": False}})
    assert not hosttools.imessage_send_approved(no, args)
    assert not hosttools.imessage_send_approved(SimpleNamespace(id=9103, status={}), args)


def test_the_ask_is_in_the_first_person_with_the_exact_words():
    from inkbox_claude.gate.manager import GateSessionManager
    m = object.__new__(GateSessionManager)
    m.store = Mock()
    m.task_note = Mock()
    m.send_to_approver = AsyncMock()
    m._arm_reminder = Mock()
    req = SimpleNamespace(id=7, chat_id="owner", schedule_id=None, summary="text Dana", original_message="text Dana")
    status = {"confirm": {"tool": SEND, "args": {"chat": "Dana Whitfield", "text": "Running late, 10 min."},
                          "kind": "send", "about": ["Dana Whitfield"]}}
    asyncio.run(m.ask_confirmation(req, status))
    said = m.send_to_approver.await_args.args[0]
    from inkbox_claude import telegram
    shown = telegram.visible(said)
    assert shown.startswith("Approval needed: Text Dana Whitfield\n")
    assert "I would send\nTo: Dana Whitfield\nOn: text message\n\nMessage: Running late, 10 min." in shown
    assert "from your Messages" not in said


def test_scopes_resolve_owner_only_explicit_and_never_automatic():
    from inkbox_claude.gate import scopes
    assert scopes.SCOPES["mac_messages_read"]["tools"] == [READ, "mcp__host__texts_brief"]
    assert scopes.SCOPES["mac_messages_read"]["read"]
    assert scopes.SCOPES["imessage_write"]["tools"] == [SEND] and not scopes.SCOPES["imessage_write"]["read"]
    for name in ("mac_messages_read", "imessage_write"):
        assert name in scopes.OWNER_ONLY_SCOPES and name in scopes.EXPLICIT_ONLY_SCOPES
        assert scopes.SCOPE_SYSTEM[name] == "mac_messages"
    assert "imessage_write" in scopes.NO_AUTOMATIC_SCOPES
    assert scopes.SYSTEM_REQUIRES["mac_messages"] == "mac_messages_link"
    assert not scopes.registry_problems()

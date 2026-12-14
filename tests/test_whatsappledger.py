"""WhatsApp ledger (whatsappledger.py): every message in every WhatsApp chat the line is in goes into
the memory graph as a named, dated, one-day transcript, read-only, with a durable cursor; its episodes
are read exactly where that chat's own stored messages are. Every name, number and id here is invented."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from inkbox_claude import whatsappledger as wl
from inkbox_claude.gate import brainaccess, episodes as E, graphmem
from inkbox_claude.gate.store import Store

GROUP = "aaaaaaaa-1111-2222-3333-444444444444"
DM = "bbbbbbbb-1111-2222-3333-444444444444"
CLINIC = "cccccccc-1111-2222-3333-444444444444"
SAM, LEE, STRANGER, BOT = "+15550000001", "+15550000002", "+15550000003", "+15550009999"
DAY1 = datetime(2026, 3, 2, 15, 0, tzinfo=timezone.utc).timestamp()      # 10:00 US Eastern
DAY2 = datetime(2026, 3, 3, 15, 0, tzinfo=timezone.utc).timestamp()


def msg(i, at, sender, text, direction="inbound", **kw):
    row = {"id": f"m{i:03d}", "at": at, "said_at": at, "direction": direction, "sender": sender,
           "text": text, "media": [], "mentions": [], "status": "received" if direction == "inbound" else "delivered",
           "blocked": False}
    row.update(kw)
    return row


class FakeReader(wl.Reader):
    def __init__(self, convs, msgs):
        self.convs, self.msgs, self.reads = convs, msgs, []

    def conversations(self):
        return [dict(c) for c in self.convs]

    def messages(self, conversation_id, after):
        self.reads.append((conversation_id, after))
        return [dict(m) for m in self.msgs.get(conversation_id, []) if m["at"] > after]


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.setenv("ASSISTANT_NAME", "Robo")
    monkeypatch.delenv("MEMORY_BACKEND", raising=False)
    monkeypatch.delenv("ACCOUNT_LEDGER_EXCLUDE", raising=False)
    store = Store(str(tmp_path / "gate.db"))
    sam = store.create_person(display="Sam Rivera", role="friend")["id"]
    store.add_contact(sam, "phone", SAM)
    store.set_thread(f"whatsapp:{GROUP}", "idle", "whatsapp",
                     {"conversation_id": GROUP, "conversation_kind": "group", "group_title": "Book Club"})
    store.set_thread("whatsapp-dm-sam", "idle", "whatsapp",
                     {"conversation_id": DM, "conversation_kind": "direct", "sender": SAM})
    brainaccess.clear_cache()
    yield store
    store._db.close()
    brainaccess.clear_cache()


def convs():
    return [{"id": GROUP, "is_group": True, "group_name": "Book Club", "remote_number": "", "latest_at": DAY2 + 60},
            {"id": DM, "is_group": False, "group_name": "", "remote_number": SAM, "latest_at": DAY1 + 600},
            {"id": CLINIC, "is_group": True, "group_name": "Riverton Clinic front desk", "remote_number": "",
             "latest_at": DAY1}]


def messages():
    return {
        GROUP: [msg(1, DAY1, SAM, "The next book is Dune, meeting Thursday at 7"),
                msg(2, DAY1 + 60, STRANGER, "I'll bring snacks", media=["photo"]),
                msg(3, DAY1 + 120, BOT, "Noted: Dune on Thursday at 7.", direction="outbound"),
                msg(4, DAY1 + 180, LEE, "hidden", blocked=True),
                msg(5, DAY1 + 240, BOT, "never went out", direction="outbound", status="failed"),
                msg(6, DAY2, LEE, "@15550000001 can you host?",
                    mentions=[{"text": "@15550000001", "phone_number": SAM, "is_agent": False}])],
        DM: [msg(7, DAY1 + 300, SAM, "Remind me to call the bank Friday"),
             msg(8, DAY1 + 600, BOT, "I will remind you Friday.", direction="outbound")],
        CLINIC: [msg(9, DAY1, LEE, "patient in room 3")],
    }


def run_sweep(store, reader, post):
    state = wl.load_state()
    asyncio.run(wl.sweep(reader, state, store=store, chats=store.whatsapp_chats(), post=post, now=DAY2 + 3600))
    wl.save_state(state)
    return state


def test_every_message_goes_in_named_dated_by_chat_and_day(world):
    store = world
    posted = []
    reader = FakeReader(convs(), messages())
    state = run_sweep(store, reader, lambda p: posted.append(p) or True)
    bodies = {p["messages"][0]["name"]: p["messages"][0] for p in posted}
    group_day1 = next(v for k, v in bodies.items() if k.startswith("wa-aaaaaaaa1111-") and "2026-03-02" in v["content"])
    assert group_day1["content"].splitlines() == [
        "WhatsApp group chat Book Club, 2026-03-02 (times US Eastern):",
        "[10:00] Sam Rivera: The next book is Dune, meeting Thursday at 7",
        f"[10:01] {STRANGER}: I'll bring snacks [photo]",          # nobody knows them yet: the number
        "[10:02] Robo: Noted: Dune on Thursday at 7.",           # what the line sent, as the assistant
    ]                                                              # blocked and failed messages left out
    group_day2 = next(v for v in bodies.values() if "2026-03-03" in v["content"])
    assert "[10:00] +15550000002: @Sam Rivera can you host?" in group_day2["content"]
    dm = next(v for k, v in bodies.items() if k.startswith("wa-bbbbbbbb1111-"))
    assert dm["content"].startswith("WhatsApp direct chat with Sam Rivera, 2026-03-02")
    assert "Robo: I will remind you Friday." in dm["content"]
    # Each episode carries its chat's access label; the group is its conversation's chat.
    assert group_day1["source_description"].endswith(f"access chat:whatsapp:{GROUP}")
    assert dm["source_description"].endswith("access chat:whatsapp-dm-sam")
    # A chat whose title looks like patient data is never read.
    assert CLINIC not in [c for c, _a in reader.reads]
    assert not any("Riverton" in p["messages"][0]["content"] for p in posted)
    assert len(posted) == 3 and state["last"]["episodes"] == 3
    # The unknown group sender is kept for the Contacts lookup, as a live overheard one is.
    from inkbox_claude.gate import heardnames
    assert STRANGER in heardnames.numbers(store)


def test_cursor_moves_only_after_the_graph_accepted(world):
    store = world
    reader = FakeReader(convs(), messages())
    state = run_sweep(store, reader, lambda p: False)
    assert state["cursors"] == {} and state["last"]["errors"] >= 1
    posted = []
    run_sweep(store, reader, lambda p: posted.append(p) or True)
    assert len(posted) == 3
    # Nothing new: nothing written again.
    again = []
    run_sweep(store, reader, lambda p: again.append(p) or True)
    assert again == []
    # One new message: only it is written.
    reader.msgs[GROUP].append(msg(10, DAY2 + 30, SAM, "Yes, my place"))
    reader.convs[0]["latest_at"] = DAY2 + 30
    run_sweep(store, reader, lambda p: again.append(p) or True)
    assert len(again) == 1 and again[0]["messages"][0]["content"].endswith("Sam Rivera: Yes, my place")


def test_a_message_at_the_cursors_second_is_not_lost(world):
    store = world
    reader = FakeReader([convs()[0]], {GROUP: [msg(1, DAY1, SAM, "first")]})
    posted = []
    run_sweep(store, reader, lambda p: posted.append(p) or True)
    reader.msgs[GROUP].append(msg(2, DAY1, LEE, "same second"))
    run_sweep(store, reader, lambda p: posted.append(p) or True)
    assert [p["messages"][0]["content"].splitlines()[-1] for p in posted] == [
        "[10:00] Sam Rivera: first", "[10:00] +15550000002: same second"]


def test_refused_when_memory_is_a_team_brain(world, monkeypatch):
    monkeypatch.setenv("WHATSAPP_LEDGER", "1")
    assert wl.enabled()
    monkeypatch.setenv("MEMORY_BACKEND", graphmem.TEAM_BRAIN)
    assert not wl.enabled()
    posted = []
    run_sweep(world, FakeReader(convs(), messages()), lambda p: posted.append(p) or True)
    assert posted == []
    monkeypatch.delenv("MEMORY_BACKEND")
    monkeypatch.delenv("WHATSAPP_LEDGER")
    assert not wl.enabled()


def test_the_inkbox_reader_only_lists_and_never_sends():
    calls = []

    def _no(*a, **k):
        raise AssertionError("the ledger must never send, react or mark read")

    def list_messages(**kw):
        calls.append(("messages", kw))
        newest_first = [SimpleNamespace(id=f"x{i}", created_at=datetime.fromtimestamp(DAY1 + 300 - i * 60, timezone.utc),
                                        source_at=None, direction=SimpleNamespace(value="inbound"),
                                        sender_number=SAM, content=f"line {i}", media=[], mentions=[],
                                        status="received", is_blocked=False) for i in range(5)]
        off = kw.get("offset", 0)
        return newest_first[off:off + kw.get("limit", 50)]

    ident = SimpleNamespace(list_whatsapp_messages=list_messages,
                            list_whatsapp_conversations=lambda **kw: calls.append(("convs", kw)) or [],
                            send_whatsapp=_no, send_whatsapp_reaction=_no, mark_whatsapp_read=_no,
                            send_whatsapp_typing=_no)
    reader = wl.InkboxReader(lambda: ident)
    assert reader.conversations() == []
    rows = reader.messages(GROUP, DAY1 + 100)        # only the messages after the cursor
    assert sorted(r["text"] for r in rows) == ["line 0", "line 1", "line 2", "line 3"]
    assert {c[0] for c in calls} == {"convs", "messages"}


def test_as_row_reads_an_sdk_message():
    m = SimpleNamespace(id="u1", created_at=datetime.fromtimestamp(DAY1, timezone.utc), source_at=None,
                        direction=SimpleNamespace(value="inbound"), sender_number=SAM, content="look",
                        media=[SimpleNamespace(content_type="image/jpeg", filename="a.jpg"),
                               SimpleNamespace(content_type="application/pdf", filename="Menu.pdf"),
                               SimpleNamespace(content_type="audio/ogg", filename="")],
                        mentions=[], status=SimpleNamespace(value="received"), is_blocked=False)
    row = wl.as_row(m)
    assert row["at"] == DAY1 and row["said_at"] == DAY1 and row["direction"] == "inbound"
    assert row["media"] == ["photo", "file: Menu.pdf", "voice note"]


def _search_as(store, chat, *, group):
    groups = graphmem.readable_groups(store, chat, is_approver=False, is_group=group, handles=[])
    return {f["fact"] for f in graphmem.search("anything", chat, False, max_facts=50, groups=groups)}


def test_ledger_episodes_are_read_where_the_chat_is(world, monkeypatch):
    store = world
    run_sweep(store, FakeReader(convs(), messages()), lambda p: True)
    gkey = wl.conv_key(GROUP)
    facts = [("book is dune", [f"wa-{gkey}-1-2"]),
             ("said in another chat", ["msg-1"]),
             ("unlisted conversation", ["wa-dddddddddddd-1-2"])]
    monkeypatch.setattr(graphmem, "_post", lambda path, payload, timeout: {"facts": [
        {"fact": f, "group_id": graphmem.SHARED_GROUP, "episodes": e} for f, e in facts]})
    graphmem.set_chat_lookup(lambda ids: {1: "tg:42"})
    brainaccess.clear_cache()
    try:
        assert brainaccess.ledger_chat(f"wa-{gkey}-1-2") == f"whatsapp:{GROUP}"
        assert brainaccess.ledger_chat("wa-dddddddddddd-1-2") is None
        # Inside the group: that group's transcript, nothing else.
        assert _search_as(store, f"whatsapp:{GROUP}", group=True) == {"book is dune"}
        # Another chat: neither the group's transcript nor an unlisted conversation.
        assert _search_as(store, "tg:42", group=False) == {"said in another chat"}
        # The owner reads everything.
        got = {f["fact"] for f in graphmem.search("anything", "owner", True, max_facts=50, groups=None)}
        assert got == {"book is dune", "said in another chat", "unlisted conversation"}
    finally:
        graphmem.set_chat_lookup(None)


def test_a_transcript_opens_as_a_legible_episode(world):
    store = world
    run_sweep(store, FakeReader(convs(), messages()), lambda p: True)
    content = ("WhatsApp group chat Book Club, 2026-03-02 (times US Eastern):\n"
               f"[10:00] Sam Rivera: The next book is Dune\n[10:01] {STRANGER}: I'll bring snacks [photo]\n"
               "[10:02] Robo: Noted.")
    name = f"wa-{wl.conv_key(GROUP)}-1-2"
    ep = E.from_graph({"id": "g1", "name": name, "content": content, "at": DAY1}, store)
    assert ep["kind"] == "whatsapp" and ep["where"]["group"] is True and ep["where"]["label"] == "Book Club"
    assert [m["who"]["name"] for m in ep["messages"]] == ["Sam Rivera", E.UNKNOWN, "Robo"]
    assert STRANGER not in json.dumps(ep)                     # never a number on the console
    assert E.parse_ref(name) == ("name", name)
    assert E.allowed(ep, None) is True
    inside = graphmem.readable_groups(store, f"whatsapp:{GROUP}", is_approver=False, is_group=True, handles=[])
    outside = graphmem.readable_groups(store, "tg:42", is_approver=False, is_group=False, handles=[])
    assert E.allowed(ep, inside) is True and E.allowed(ep, outside) is False

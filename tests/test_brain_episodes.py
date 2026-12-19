"""The brain's episodes and files read whole (gate/episodes.py, console/brain.py, the memory_episodes run
tool and the stored-file search's chat and episode filters). Every name, number, chat and file here is
invented; the graph is a fake answered in memory and nothing reaches a live service."""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from inkbox_claude import filestore
from inkbox_claude.console import access, brain, memgraph, routes
from inkbox_claude.gate import brainaccess, episodes as E, graphmem, hosttools, ledgerfiles
from tests.test_graphmem import _people_store

T0 = 1_765_000_000.0          # an invented afternoon
GROUP_TAG = "[telegram group: Club | from: Bob]\n"


def _at(store, mid, ts):
    with store._lock:
        store._db.execute("UPDATE messages SET created_at=? WHERE id=?", (ts, mid))
        store._db.commit()


@pytest.fixture(autouse=True)
def owner_name(monkeypatch):
    monkeypatch.setattr("inkbox_claude.instance.OWNER_NAME", "Sam Owner")
    monkeypatch.setenv("OWNER_NAME", "Sam Owner")
    monkeypatch.delenv("OWNER_FIRST_NAME", raising=False)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Ann's and Bob's chats, the owner's chat, a group, a long message, chatter and bookkeeping."""
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.setenv("FILE_STORE_DIR", str(tmp_path / "files"))
    monkeypatch.setenv("ASSISTANT_NAME", "Blatbot")
    monkeypatch.delenv("MEMORY_GRAPH_URL", raising=False)
    monkeypatch.delenv("MEMORY_GRAPH_CONTAINER", raising=False)
    monkeypatch.delenv("GRAPHITI_URL", raising=False)
    store, ann, bob = _people_store(tmp_path)
    graphmem.set_chat_lookup(store.message_chats)
    brainaccess.clear_cache()
    media = tmp_path / "media"
    media.mkdir()
    venue = media / "imsg-ann-7.jpg"
    venue.write_bytes(b"\xff\xd8 an invented photo")
    ids = {}

    def say(key, chat, kind, text, mode, ts, role=None):
        ids[key] = store.add_message(chat, kind, text, mode, role=role)
        _at(store, ids[key], ts)

    say("ann1", "im-ann", "inbound", "Hi! About the venue for Saturday:\n\nThe garden room holds 40.\nThe hall holds 120.",
        "imessage", T0)
    say("bot1", "im-ann", "outbound", "Thanks Ann, I will pass that on.", "imessage", T0 + 60, role="answer")
    say("ack", "im-ann", "outbound", "On it.", "imessage", T0 + 61, role="ack")
    say("ann2", "im-ann", "inbound", "Here is the room.\n\n[Attachments received — saved locally. Use the Read tool to "
        f"view images/files:]\n- {venue} (image/jpeg)", "imessage", T0 + 120)
    say("bob1", "im-bob", "inbound", "My private note: the gate code is 4471, the garden key is under the mat.",
        "imessage", T0 + 200)
    say("grp", "tg:-77", "inbound", GROUP_TAG + "Bob here. I vote for the hall.", "telegram", T0 + 300)
    say("own", "owner", "inbound", "What did Ann say about the venue?", "telegram", T0 + 400)
    say("sys", "owner", "system", "Approved request #1138 (console).", "", T0 + 401)
    say("long", "owner", "inbound", "Start of a long one.\n" + ("line of the long message\n" * 2000) + "The very end.",
        "telegram", T0 + 500)
    say("phi", "im-ann", "inbound", "The patient chart for the clinic is attached.", "imessage", T0 + 600)
    stored = filestore.add(path=str(venue), original_name="room.jpg", channel="imessage", chat_id="im-ann",
                           chat="Ann", sender="Ann", at=T0 + 120, content_type="image/jpeg")
    html = tmp_path / "page.html"
    html.write_text("<script>alert(1)</script>", "utf-8")
    page = filestore.add(path=str(html), original_name="page.html", channel="telegram", chat_id="tg:-77", chat="Club",
                         sender="Bob", at=T0 + 300, content_type="text/html")
    secret = tmp_path / "claims.pdf"
    secret.write_bytes(b"%PDF-1.4 invented")
    held = filestore.add(path=str(secret), original_name="patient claims.pdf", channel="imessage", chat_id="im-bob",
                         chat="Bob", sender="Bob", at=T0 + 210, content_type="application/pdf")
    yield SimpleNamespace(store=store, ids=ids, ann=ann, bob=bob, photo=stored, page=page, held=held, venue=venue)
    graphmem.set_chat_lookup(None)


def ref(w, key):
    return E.msg_ref(w.ids[key])


# ---- reading one episode, legibly ----------------------------------------------------------------------------------
def test_an_episode_is_who_where_when_and_the_words_whole_with_line_breaks(world):
    ep = E.get(world.store, ref(world, "ann1"))
    assert ep["who"] == {"name": "Ann", "role": "person"}
    assert ep["where"]["label"] == "Ann" and ep["where"]["channel"] == "imessage"
    assert ep["at"] == T0
    assert ep["text"] == "Hi! About the venue for Saturday:\n\nThe garden room holds 40.\nThe hall holds 120."
    assert ep["line"] == "Hi! About the venue for Saturday:"


def test_a_group_message_names_its_sender_and_never_shows_the_routing_note(world):
    ep = E.get(world.store, ref(world, "grp"))
    assert ep["who"] == {"name": "Bob", "role": "person"} and ep["where"]["group"] is True
    assert ep["text"] == "Bob here. I vote for the hall." and "telegram group" not in json.dumps(E.public(ep))


def test_the_owner_and_the_bot_are_named_as_themselves(world):
    assert E.get(world.store, ref(world, "own"))["who"] == {"name": "Sam Owner", "role": "owner"}
    assert E.get(world.store, ref(world, "bot1"))["who"] == {"name": "Blatbot", "role": "bot"}


def test_a_long_message_comes_back_whole(world):
    ep = E.get(world.store, ref(world, "long"))
    assert ep["text"].startswith("Start of a long one.") and ep["text"].endswith("The very end.")
    assert ep["text"].count("line of the long message") == 2000


def test_the_attachment_note_is_a_file_not_words(world):
    ep = E.get(world.store, ref(world, "ann2"))
    assert ep["text"] == "Here is the room." and "Attachments" not in ep["text"] and "/" not in ep["text"]
    files = E.files_of(ep)
    assert [f["name"] for f in files] == ["room.jpg"] and files[0]["kind"] == "photo"
    assert files[0]["ref"] == E.file_ref(world.photo) and "path" not in E.public_file(files[0])


def test_bookkeeping_rows_lose_their_ids_and_open_only_when_asked_for(world):
    ep = E.get(world.store, ref(world, "sys"))
    assert ep["who"]["role"] == "bot" and "#" not in ep["text"] and "Approved request" in ep["text"]
    listed = {e["id"] for e in E.find(world.store, limit=60)["episodes"]}
    assert ref(world, "sys") not in listed


def test_text_that_may_concern_patients_is_withheld(world):
    ep = E.get(world.store, ref(world, "phi"))
    assert ep["withheld"] and ep["text"] == E.WITHHELD and ep["line"] == E.WITHHELD


def test_conversation_steps_before_and_after_in_the_same_chat_without_chatter(world):
    ep = E.get(world.store, ref(world, "bot1"))
    before, after = E.conversation(world.store, ep, 3)
    assert [e["id"] for e in before] == [ref(world, "ann1")]
    assert [e["id"] for e in after] == [ref(world, "ann2"), ref(world, "phi")]


# ---- finding episodes ---------------------------------------------------------------------------------------------------
def test_newest_first_without_chatter(world):
    got = [e["id"] for e in E.find(world.store, limit=60)["episodes"]]
    assert got[0] == ref(world, "phi") and ref(world, "ack") not in got
    assert got == sorted(got, key=lambda r: -E.get(world.store, r)["at"])


def test_by_words_person_chat_and_time(world):
    s = world.store
    assert [e["id"] for e in E.find(s, q="garden room")["episodes"]] == [ref(world, "ann1")]
    by_ann = {e["id"] for e in E.find(s, person="Ann")["episodes"]}
    assert by_ann == {ref(world, "ann1"), ref(world, "ann2"), ref(world, "phi")}
    assert {e["id"] for e in E.find(s, person="Bob")["episodes"]} == {ref(world, "bob1"), ref(world, "grp")}
    club = E.chat_ref("tg:-77")
    assert [e["id"] for e in E.find(s, chat=club)["episodes"]] == [ref(world, "grp")]
    window = E.find(s, since=str(T0 + 100), until=str(T0 + 250))["episodes"]
    assert {e["id"] for e in window} == {ref(world, "ann2"), ref(world, "bob1")}


def test_a_person_is_found_in_a_group_that_names_senders_by_handle(world, monkeypatch):
    s = world.store
    monkeypatch.setattr(s, "name_for_phone", lambda number: "Bob" if number.endswith("0122") else "")
    mid = s.add_message("whatsapp:club", "inbound", "[inkbox:group_whatsapp group='Club' from=+13475550122]\nCount me in.",
                        "whatsapp")
    _at(s, mid, T0 + 700)
    ep = E.get(s, E.msg_ref(mid))
    assert ep["who"] == {"name": "Bob", "role": "person"} and ep["text"] == "Count me in."
    assert E.msg_ref(mid) in {e["id"] for e in E.find(s, person="Bob")["episodes"]}
    assert E.msg_ref(mid) not in {e["id"] for e in E.find(s, person="Ann")["episodes"]}
    heard = s.add_message("whatsapp:club", "inbound", "+13475550122: I can drive two people.", "whatsapp", role="overheard")
    _at(s, heard, T0 + 710)
    ep = E.get(s, E.msg_ref(heard))
    assert ep["who"] == {"name": "Bob", "role": "person"} and ep["text"] == "I can drive two people."
    assert E.msg_ref(heard) in {e["id"] for e in E.find(s, person="Bob")["episodes"]}


def test_pages_follow_one_another_with_no_gap_and_no_repeat(world):
    seen, cursor = [], ""
    for _ in range(10):
        page = E.find(world.store, limit=2, cursor=cursor)
        seen += [e["id"] for e in page["episodes"]]
        cursor = page["next"]
        if not cursor:
            break
    everything = [e["id"] for e in E.find(world.store, limit=60)["episodes"]]
    assert seen == everything and len(set(seen)) == len(seen)


# ---- who may read what ----------------------------------------------------------------------------------------------------
def _groups_for(store, chat, sender, owner=False):
    return graphmem.groups_for_request(store, SimpleNamespace(chat_id=chat, sender=sender), owner)


def test_a_person_reads_their_own_exchange_and_never_another_persons(world):
    s = world.store
    ann = _groups_for(s, "im-ann", "+12015550111")
    assert E.get(s, ref(world, "ann1"), groups=ann) is not None
    assert E.get(s, ref(world, "bob1"), groups=ann) is None
    assert E.get(s, ref(world, "own"), groups=ann) is None
    listed = {e["id"] for e in E.find(s, limit=60, groups=ann)["episodes"]}
    assert ref(world, "bob1") not in listed and ref(world, "own") not in listed and ref(world, "ann1") in listed


def test_a_group_reads_only_its_own_conversation_even_when_the_owner_asks(world):
    s = world.store
    grp = _groups_for(s, "tg:-77", "telegram:1", owner=True)
    assert {e["id"] for e in E.find(s, limit=60, groups=grp)["episodes"]} == {ref(world, "grp")}


def test_no_access_reads_nothing_and_the_owner_reads_everything(world):
    s = world.store
    assert E.find(s, limit=60, groups=[])["episodes"] == []
    assert E.get(s, ref(world, "bob1"), groups=[]) is None
    assert E.get(s, ref(world, "bob1"), groups=None) is not None


def test_a_subject_grant_opens_no_ones_raw_words(world):
    s = world.store
    assert not E.allowed(E.get(s, ref(world, "own")), ["topic:riverton_derm"])


def test_ledger_episodes_follow_the_team_rule(monkeypatch, tmp_path):
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    (tmp_path / "account-ledger.json").write_text(json.dumps({"access": {"-900": {"team": "cobalt", "members": [501]}}}))
    brainaccess.clear_cache()
    team = {"kind": "telegram", "graph": "tgacct--900-1-2"}
    assert E.allowed(team, None)
    assert E.allowed(team, ["blatbot_tg_501", "team:cobalt", "tgmember:501"])
    assert not E.allowed(team, ["blatbot_tg_601", graphmem.ALL_CHATS])
    assert not E.allowed({"kind": "mail", "graph": "gmail-0123456789abcdef-x"}, ["blatbot_tg_601", graphmem.ALL_CHATS])


# ---- the ledgers' transcripts and emails, laid out as messages ------------------------------------------------------------
TRANSCRIPT = ("Telegram group chat Example Team, 2026-12-01 (times US Eastern):\n"
              "[09:05] Dana Example: The venue is booked.\n[09:07] Sam Owner: Great, which room?\n"
              "[09:09] Dana Example: The hall, with token=abcdef1234567890abcdef in the link.")
MAIL = ("From: Dana Example <dana@example.org>\nTo: Sam Owner <sam@example.org>\nCc: \nSubject: Venue\n"
        "Date: Mon, 1 Dec 2026 09:00:00 -0500\nAttachments: floorplan.pdf\n\nHi Sam,\n\nThe hall is ours.\n\nDana")


def test_a_telegram_transcript_reads_as_messages_and_a_mail_as_a_mail():
    ep = E.from_graph({"id": "u1", "name": "tgacct--900-5-9", "content": TRANSCRIPT, "at": "2026-12-01T14:05:00Z"})
    assert ep["kind"] == "telegram" and ep["where"] == {"label": "Example Team", "channel": "telegram",
                                                       "chat": E.chat_ref("tg:-900"), "group": True}
    assert [m["who"]["name"] for m in ep["messages"]] == ["Dana Example", "Sam Owner", "Dana Example"]
    assert ep["messages"][1]["who"]["role"] == "owner" and ep["messages"][0]["text"] == "The venue is booked."
    assert "abcdef1234567890abcdef" not in json.dumps(ep)
    mail = E.from_graph({"id": "u2", "name": "gmail-0123456789abcdef-m1", "content": MAIL, "at": "2026-12-01T14:00:00Z"})
    assert mail["who"]["name"] == "Dana Example" and mail["subject"] == "Venue"
    assert mail["text"] == "Hi Sam,\n\nThe hall is ours.\n\nDana" and mail["mail_files"] == ["floorplan.pdf"]


def test_ledger_episodes_join_the_list_and_open_with_their_facts(world, monkeypatch):
    monkeypatch.setenv("MEMORY_GRAPH_URL", "http://neo4j.invalid:7474")
    monkeypatch.setenv("MEMORY_GRAPH_GROUP", "g1")
    rows = {"0b6c5f0e-1111-4222-8333-944455556666": {"id": "0b6c5f0e-1111-4222-8333-944455556666", "name": "tgacct--900-5-9", "content": TRANSCRIPT, "at": "2026-12-20T14:05:00Z"}}
    monkeypatch.setattr(memgraph, "ledger_episodes", lambda **kw: list(rows.values()))
    monkeypatch.setattr(memgraph, "ledger_after", lambda **kw: [])
    # The episode itself and a fact's episodes come from the memory service over HTTP (tests/fake_memory_service.py);
    # what was learned from the episode is still the graph store's MENTIONS links.
    from tests.fake_memory_service import serve
    serve(monkeypatch, rows, {"f1": {"episodes": ["tgacct--900-5-9", f"msg-{world.ids['ann1']}"]}})
    monkeypatch.setattr(memgraph, "episode_facts", lambda uuid, limit=40: [
        {"id": "f1", "rel": "BOOKED", "fact": "Dana booked the hall.", "valid": "", "invalid": "",
         "nodes": [{"id": "n1", "name": "Dana Example"}, {"id": "n2", "name": "the hall"}]}])
    top = E.find(world.store, limit=3)["episodes"]
    assert top[0]["id"] == "g-0b6c5f0e-1111-4222-8333-944455556666" and top[0]["line"] == "The venue is booked."
    view = brain.episode(world.store, "g-0b6c5f0e-1111-4222-8333-944455556666")
    assert view["episode"]["facts"][0]["nodes"][0]["id"] == "n1"
    assert [e["id"] for e in brain.episodes(world.store, {"fact": "f1"})["episodes"]] == ["g-0b6c5f0e-1111-4222-8333-944455556666", ref(world, "ann1")]


# ---- files ---------------------------------------------------------------------------------------------------------------------
def test_files_are_found_by_name_person_chat_time_and_episode(world):
    s = world.store
    assert [f["name"] for f in E.find_files(s, q="room")["files"]] == ["room.jpg"]
    assert {f["name"] for f in E.find_files(s, person="Bob")["files"]} == {"page.html", "patient claims.pdf"}
    assert [f["name"] for f in E.find_files(s, chat=E.chat_ref("tg:-77"))["files"]] == ["page.html"]
    assert [f["name"] for f in E.find_files(s, since=str(T0 + 250))["files"]] == ["page.html"]
    room = E.find_files(s, q="room")["files"][0]
    assert room["episode"] == ref(world, "ann2")
    assert [f["name"] for f in E.find_files(s, episode=ref(world, "ann2"))["files"]] == ["room.jpg"]


def test_a_file_is_served_only_from_the_stores_own_index(world):
    assert E.file_by_ref(E.file_ref(world.photo))[2] == str(world.venue.resolve())
    for bad in ("../../etc/passwd", "f-" + "0" * 16, str(world.venue), "f-../x", ""):
        assert E.file_by_ref(bad) is None
    assert brain.file_to_serve("../../etc/passwd", False) == ("missing", {})


def test_serving_sends_the_right_type_and_never_runs_a_page(world):
    state, got = brain.file_to_serve(E.file_ref(world.photo), False)
    assert state == "ok" and got["headers"]["Content-Type"] == "image/jpeg"
    assert got["headers"]["Content-Disposition"].startswith("inline;")
    _, dl = brain.file_to_serve(E.file_ref(world.photo), True)
    assert dl["headers"]["Content-Disposition"].startswith("attachment;")
    _, page = brain.file_to_serve(E.file_ref(world.page), False)
    assert page["headers"]["Content-Type"] == "application/octet-stream"
    assert page["headers"]["Content-Disposition"].startswith("attachment;")
    assert page["headers"]["X-Content-Type-Options"] == "nosniff"
    assert brain.file_to_serve(E.file_ref(world.held), False) == ("withheld", {})


# ---- the console routes -------------------------------------------------------------------------------------------------------
def _client(world, monkeypatch):
    monkeypatch.setattr(access, "is_tailnet_peer", lambda r: True)
    app = web.Application()
    routes.register(app, SimpleNamespace(sessions=SimpleNamespace(store=world.store), cfg=SimpleNamespace()))
    return TestClient(TestServer(app))


def test_console_routes_list_open_and_serve(world, monkeypatch):
    async def go():
        async with _client(world, monkeypatch) as c:
            page = await (await c.get("/console/api/memory/episodes?limit=3")).json()
            assert len(page["episodes"]) == 3 and page["next"]
            assert all("text" not in e and "_raw" not in e for e in page["episodes"])
            one = await (await c.get(f"/console/api/memory/episode?ref={ref(world, 'ann2')}")).json()
            assert one["episode"]["text"] == "Here is the room."
            assert one["episode"]["files"][0]["name"] == "room.jpg"
            assert [e["id"] for e in one["before"]] == [ref(world, "ann1"), ref(world, "bot1")]
            assert "im-ann" not in json.dumps(one) and "+1201" not in json.dumps(one)
            assert (await c.get("/console/api/memory/episode?ref=m-999999")).status == 404
            facets = await (await c.get("/console/api/memory/brain/facets")).json()
            assert {"Ann", "Bob", "Sam Owner"} <= {p["name"] for p in facets["people"]}
            files = await (await c.get("/console/api/memory/files?q=room")).json()
            fref = files["files"][0]["ref"]
            got = await c.get(f"/console/api/memory/file?ref={fref}")
            assert got.status == 200 and got.headers["Content-Type"] == "image/jpeg"
            assert await got.read() == world.venue.read_bytes()
            assert (await c.get(f"/console/api/memory/file?ref={E.file_ref(world.held)}")).status == 403
            assert (await c.get("/console/api/memory/file?ref=..%2F..%2Fetc%2Fpasswd")).status == 404
    asyncio.run(go())


def test_the_routes_sit_behind_the_tailnet_gate(world):
    async def go():
        app = web.Application()
        routes.register(app, SimpleNamespace(sessions=SimpleNamespace(store=world.store), cfg=SimpleNamespace()))
        async with TestClient(TestServer(app)) as c:
            for path in ("/console/api/memory/episodes", f"/console/api/memory/file?ref={E.file_ref(world.photo)}"):
                assert (await c.get(path)).status == 404
    asyncio.run(go())


# ---- the run tool -----------------------------------------------------------------------------------------------------------------
def test_the_owner_run_reads_the_words_whole_with_who_where_and_when(world):
    out = hosttools.memory_episodes({"query": "venue saturday"}, None, world.store)
    assert "Ann | Ann on iMessage |" in out
    assert "The garden room holds 40.\nThe hall holds 120." in out
    opened = hosttools.memory_episodes({"episode": ref(world, "ann2"), "around": 1}, None, world.store)
    assert "BEFORE IT" in opened and "Thanks Ann" in opened and "room.jpg (stored_name " in opened


def test_a_run_for_someone_else_reads_only_what_they_may(world):
    s = world.store
    ann = _groups_for(s, "im-ann", "+12015550111")
    assert "gate code" not in hosttools.memory_episodes({"query": "garden"}, ann, s)
    assert "No episode" in hosttools.memory_episodes({"episode": ref(world, "bob1")}, ann, s)
    assert "withheld" not in hosttools.memory_episodes({"person": "Ann"}, ann, s)
    assert "patient" not in hosttools.memory_episodes({"person": "Ann"}, ann, s)
    assert hosttools.memory_episodes({"query": "x"}, [], s).startswith("ERROR")


def test_a_very_long_episode_comes_in_pages_never_cut(world):
    args = {"episode": ref(world, "long"), "around": 0}
    pages = [hosttools.memory_episodes(args, None, world.store)]
    while "(continues: call memory_episodes" in pages[-1]:
        nxt = int(pages[-1].split("offset=")[-1].split(";")[0])
        pages.append(hosttools.memory_episodes(dict(args, offset=nxt), None, world.store))
    assert len(pages) >= 2 and "The very end." not in pages[0]
    assert pages[-1].rstrip().endswith("(end of this episode)") and "The very end." in pages[-1]
    body = "".join(p.split("\n", 2)[2].rsplit("\n(", 1)[0] for p in pages)
    assert body == E.get(world.store, ref(world, "long"))["text"]


def test_the_tool_is_registered_under_memory_read():
    from inkbox_claude.gate import jevagent, scopes
    assert "mcp__host__memory_episodes" in scopes.SCOPES["memory_read"]["tools"]
    assert "mcp__host__memory_episodes" in jevagent.VIRTUAL_TOOLS
    assert scopes.SCOPES["memory_read"].get("read") is True


# ---- stored files: chat and episode filters ---------------------------------------------------------------------------------------
def test_stored_file_search_narrows_by_chat_and_by_episode(world):
    manager = SimpleNamespace(store=world.store, _asked_by_owner=lambda r: True)
    req = SimpleNamespace(chat_id="owner")
    by_chat = ledgerfiles.search({"query": "", "chat": "club"}, manager, req)
    assert "page.html" in by_chat and "room.jpg" not in by_chat
    by_ep = ledgerfiles.search({"query": "", "episode": ref(world, "ann2")}, manager, req)
    assert "room.jpg" in by_ep and "page.html" not in by_ep
    # Someone else's request still sees only its own chat's files, whatever it narrows to.
    other = SimpleNamespace(store=world.store, _asked_by_owner=lambda r: False)
    assert "room.jpg" not in ledgerfiles.search({"query": "", "episode": ref(world, "ann2")}, other,
                                                 SimpleNamespace(chat_id="tg:-77"))

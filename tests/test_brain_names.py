"""The brain's rows name who said what and where (gate/heardnames.py, gate/episodes.py, console/brain.py).

The owner reads the brain's episodes, so they must read legibly (2026-12-12). A WhatsApp group
names its senders only by number, and a sender the room kept the bot quiet for never became a person, so the
Apple Contacts lookup never asked about them and every such row read "Someone". Every name, number, chat and
file here is invented; the Mac link and the messaging service are fakes answered in memory."""

from __future__ import annotations

import asyncio
import json
import types

import pytest

from inkbox_claude import filestore, gateway, telegram, whatsapp
from inkbox_claude.config import BridgeConfig
from inkbox_claude.console import brain
from inkbox_claude.gate import contactnames, episodes as E, graphmem, heardnames, hosttools, ownertext
from tests.test_graphmem import _people_store

GROUP = "whatsapp:44444444-4444-4444-4444-444444444444"
DANA = "+15550107001"      # in Apple Contacts (the fake Mac below)
LEE = "+15550107002"       # nobody knows this one
KIM = "+15550107003"       # nobody knows this one either
PAT = "+15550107004"       # only the messaging service's contact book knows this one


@pytest.fixture(autouse=True)
def names_env(monkeypatch):
    monkeypatch.setattr("inkbox_claude.instance.OWNER_NAME", "Sam Owner")
    monkeypatch.setenv("OWNER_NAME", "Sam Owner")
    monkeypatch.setenv("ASSISTANT_NAME", "Blatbot")
    monkeypatch.delenv("OWNER_FIRST_NAME", raising=False)
    monkeypatch.delenv("MEMORY_GRAPH_URL", raising=False)
    monkeypatch.delenv("MEMORY_GRAPH_CONTAINER", raising=False)
    monkeypatch.delenv("GRAPHITI_URL", raising=False)
    heardnames._cache.clear()


@pytest.fixture
def room(tmp_path, monkeypatch):
    """A WhatsApp group the bot was kept quiet in: three people nobody has a record for, by number."""
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.setenv("FILE_STORE_DIR", str(tmp_path / "files"))
    store, _ann, _bob = _people_store(tmp_path)
    graphmem.set_chat_lookup(store.message_chats)
    store.set_thread(GROUP, "idle", "whatsapp", {"conversation_kind": "group", "group_title": "Weekend plans"})
    ids = {}
    for key, sender, words in (("lee1", LEE, "I'll bring the chairs"), ("dana1", DANA, "And the grill?"),
                               ("kim1", KIM, "Count me in"), ("lee2", LEE, "Leaving at 6"),
                               ("pat1", PAT, "Running late")):
        ids[key] = store.add_message(GROUP, "inbound", f"{sender}: {words}", "whatsapp", role="overheard")
    yield types.SimpleNamespace(store=store, ids=ids)
    graphmem.set_chat_lookup(None)


def _ep(room, key):
    return E.get(room.store, E.msg_ref(room.ids[key]))


def _mac(names):
    """The Mac link's Contacts answer: which of the asked numbers a contact owns."""
    asked = []

    def ask(handles):
        asked.append(list(handles))
        return [{"name": n, "handles": [h]} for h, n in names.items() if h in handles]
    ask.asked = asked
    return ask


def _contacts_pass(store, names):
    heardnames.seed(store)
    ask = _mac(names)
    res = asyncio.run(contactnames.lookup(store, ask=ask, telegram_phones=lambda ids: asyncio.sleep(0, {})))
    return res, ask


# ---- the cause: a number nobody has a record for ------------------------------------------------------------------
def test_unknown_group_senders_are_told_apart_and_never_shown_by_number(room):
    lee, dana, kim, lee2 = (_ep(room, k) for k in ("lee1", "dana1", "kim1", "lee2"))
    assert [e["who"]["name"] for e in (lee, dana, kim, lee2)] == ["Someone A", "Someone B", "Someone C", "Someone A"]
    shown = json.dumps([E.public(e) for e in (lee, dana, kim, lee2)])
    for number in (LEE, DANA, KIM, LEE[2:], DANA[-7:]):
        assert number not in shown.replace(LEE + ":", "")  # the stored row keeps it; nothing shown does


def test_a_contacts_pass_asks_about_group_senders_and_names_their_rows(room):
    res, ask = _contacts_pass(room.store, {DANA: "Dana Whitfield"})
    assert res["ok"] and DANA in ask.asked[0] and LEE in ask.asked[0] and KIM in ask.asked[0]
    assert _ep(room, "dana1")["who"] == {"name": "Dana Whitfield", "role": "person"}
    # The others are still told apart, in the order they first spoke, never by number.
    assert [_ep(room, k)["who"]["name"] for k in ("lee1", "kim1", "lee2")] == ["Someone A", "Someone B", "Someone A"]


def test_old_rows_are_named_when_read_with_no_backfill_of_the_stored_words(room):
    before = [dict(r) for r in E._rows(room.store, "SELECT id, text FROM messages WHERE chat_id=?", [GROUP])]
    _contacts_pass(room.store, {DANA: "Dana Whitfield"})
    after = [dict(r) for r in E._rows(room.store, "SELECT id, text FROM messages WHERE chat_id=?", [GROUP])]
    assert before == after
    assert _ep(room, "dana1")["who"]["name"] == "Dana Whitfield"


def test_a_name_from_the_messaging_services_contact_book_is_used_when_apple_has_none(room):
    assert heardnames.note(room.store, PAT, title="Weekend plans", chat_id=GROUP, platform_name="Pat Rivera") is True
    _contacts_pass(room.store, {DANA: "Dana Whitfield"})
    assert _ep(room, "pat1")["who"]["name"] == "Pat Rivera"
    # Apple Contacts wins over the contact book.
    heardnames.note(room.store, DANA, title="Weekend plans", chat_id=GROUP, platform_name="D.W.")
    assert _ep(room, "dana1")["who"]["name"] == "Dana Whitfield"


def test_a_renamed_or_removed_contact_stops_showing_its_old_name(room):
    _contacts_pass(room.store, {DANA: "Dana Whitfield"})
    _contacts_pass(room.store, {})
    assert _ep(room, "dana1")["who"]["name"].startswith("Someone ")


def test_a_sender_heard_only_in_a_patient_data_group_is_never_kept_or_asked_about(room):
    assert heardnames.note(room.store, "+15550107099", title="Clinic patient scheduling", chat_id="whatsapp:x") is False
    assert "+15550107099" not in heardnames.numbers(room.store)


def test_the_mac_being_away_changes_nothing(room):
    heardnames.seed(room.store)
    res = asyncio.run(contactnames.lookup(room.store, ask=lambda h: None, telegram_phones=lambda ids: asyncio.sleep(0, {})))
    assert res["ok"] is False
    assert _ep(room, "dana1")["who"]["name"] == "Someone B"


# ---- finding a group sender by the name now shown ------------------------------------------------------------------------
def test_person_search_finds_a_group_sender_by_the_name_shown(room):
    _contacts_pass(room.store, {DANA: "Dana Whitfield"})
    found = E.find(room.store, person="Dana Whitfield")["episodes"]
    assert [e["id"] for e in found] == [E.msg_ref(room.ids["dana1"])]
    text = hosttools.memory_episodes({"person": "Dana"}, None, room.store)
    assert "Dana Whitfield" in text and "And the grill?" in text and DANA not in text
    assert [e["id"] for e in E.find(room.store, person="Someone A")["episodes"]] == [
        E.msg_ref(room.ids["lee2"]), E.msg_ref(room.ids["lee1"])]


def test_the_person_filter_never_offers_an_unnamed_someone(room):
    people = [p["name"] for p in brain.facets(room.store)["people"]]
    assert not any(p.startswith("Someone") for p in people)


# ---- the WhatsApp reader keeps the number and the contact book's name -------------------------------------------------------
def test_a_whatsapp_group_message_keeps_its_senders_number_and_contact_name(room, monkeypatch):
    gw = gateway.InkboxGateway(BridgeConfig(require_signature=False, allow_all_users=True))
    nudged = []
    monkeypatch.setattr(contactnames, "nudge", lambda manager: nudged.append(manager))
    room.store.set_response_mode(GROUP, "mention") if hasattr(room.store, "set_response_mode") else None
    gw.sessions = types.SimpleNamespace(store=room.store, get=lambda chat: None)
    contact = types.SimpleNamespace(id="ct-1", given_name="Avery", family_name="Hale")
    gw._inkbox = types.SimpleNamespace(contacts=types.SimpleNamespace(lookup=lambda **kw: [contact]))
    gw._identity = types.SimpleNamespace(id="11111111-1111-1111-1111-111111111111", whatsapp_enabled=True)
    gw._group_mode_blocks_reply = lambda chat_id, text: True
    sender = "+15550107005"
    event = {"event_type": "whatsapp.received", "id": "evt-g9", "data": {"message": {
        "id": "g9", "direction": "inbound", "agent_identity_id": "11111111-1111-1111-1111-111111111111",
        "conversation_id": GROUP.split(":", 1)[1], "sender_number": sender, "remote_number": None,
        "local_number": "+15550000229", "participants": [sender, LEE], "is_group": True,
        "group_name": "Weekend plans", "content": "Saving seats", "agent_mentioned": False}}}
    response = asyncio.run(whatsapp.receive(gw, event))
    assert json.loads(response.text)["mode"] == "blocked"
    assert heardnames.name(room.store, sender) == "Avery Hale" and nudged
    row = E.message_rows(room.store, chats=[GROUP], limit=1)[0]
    assert E.from_message(row, E.Names(room.store))["who"]["name"] == "Avery Hale"


# ---- where it was said ----------------------------------------------------------------------------------------------------
def test_each_row_says_where_it_was_said_without_the_persons_name_twice(room):
    s = room.store
    ann_in = s.add_message("im-ann", "inbound", "See you there", "imessage")
    bot_out = s.add_message("im-ann", "outbound", "Noted, thanks.", "imessage", role="answer")
    own = s.add_message("owner", "inbound", "What did Ann say?", "telegram")
    tg = s.add_message("tg:-77", "inbound", "[telegram group: Club | from: Bob]\nBob here.", "telegram")
    get = lambda mid: E.get(s, E.msg_ref(mid))  # noqa: E731
    assert get(ann_in)["place"] == ""                   # Ann in her own chat: her name once
    assert get(bot_out)["place"] == "Ann"               # the bot's reply, in Ann's chat
    assert get(own)["place"] == ""                      # the owner's own chat with the bot: the default place
    assert get(tg)["place"] == "Club"                   # a group: its title
    assert _ep(room, "lee1")["place"] == "Weekend plans"
    row = brain.episodes(s, {"q": "Bob here"})["episodes"][0]
    assert row["place"] == "Club" and row["where"]["label"] == "Club"


# ---- the gateway's own markers never reach an episode -------------------------------------------------------------------------
def test_an_episode_reads_without_any_marker_of_the_gateways_own(room):
    s = room.store
    b0, b1 = telegram.BOLD
    card = (f"{b0}Run — Book the hall{b1}\nWaiting {b0}on the venue{b1}{ownertext.DETAIL}The long part."
            f"{telegram.QUOTE_START}quoted{telegram.QUOTE_END}{telegram.EMAIL[0]}mail words{telegram.EMAIL[1]}")
    mid = s.add_message("owner", "outbound", card, "telegram", role="notice")
    ep = E.get(s, E.msg_ref(mid))
    marks = E.gateway_marks()
    assert len(marks) >= 12
    for field in (ep["text"], ep["line"], E.render(ep), E.brief(ep)):
        assert not any(c in field for c in marks), field
    assert ep["line"] == "Run — Book the hall"
    assert "Waiting on the venue" in ep["text"] and "The long part." in ep["text"] and "mail words" in ep["text"]
    row = brain.episodes(s, {"q": "Book the hall"})["episodes"][0]
    assert not any(c in json.dumps(row, ensure_ascii=False) for c in marks)


def test_a_card_kept_at_rest_and_opened_reads_once_opened(room):
    s = room.store
    mid = s.add_message("owner", "outbound", f"At rest{ownertext.CARD_FULL}Opened whole", "telegram", role="notice")
    assert E.get(s, E.msg_ref(mid))["text"] == "Opened whole"


def test_every_private_use_marker_written_in_the_gateway_source_is_stripped():
    import pathlib
    import re
    root = pathlib.Path(E.__file__).resolve().parent.parent
    found = set()
    for p in root.rglob("*.py"):
        text = p.read_text(errors="ignore")
        found |= set(re.findall("[-]", text))
        found |= {chr(int(h, 16)) for h in re.findall(r"\\u(e0[0-9a-fA-F]{2})", text)}
    assert found and found <= set(E.gateway_marks()), sorted(hex(ord(c)) for c in found - set(E.gateway_marks()))


def test_a_private_use_character_a_person_typed_stays(room):
    mid = room.store.add_message("im-ann", "inbound", "Sent from my  phone", "imessage")
    assert "" in E.get(room.store, E.msg_ref(mid))["text"]


# ---- a file row says which file it is -----------------------------------------------------------------------------------------
def _file(tmp_path, name, mime, body=b"x", sender="Ann", chat="im-ann", chat_name="Ann"):
    path = tmp_path / name
    path.write_bytes(body)
    return filestore.add(path=str(path), original_name=name, channel="imessage", chat_id=chat, chat=chat_name,
                         sender=sender, at=1_765_000_000.0, content_type=mime)


def test_a_photo_row_is_its_own_picture_and_one_whole_line_of_what_was_read(room, tmp_path):
    photo = _file(tmp_path, "photo.png", "image/png", b"\x89PNG invented")
    filestore.save_text(photo, "# Description\n\n**A long table** set for twelve in a garden room, with lanterns "
                               "strung overhead and a chalkboard menu by the door that lists three courses.\nMore.")
    sheet = _file(tmp_path, "file.bin", "application/octet-stream")
    rows = {r["name"]: r for r in brain.files(room.store, {})["files"]}
    assert rows["photo.png"]["thumb"] is True
    assert rows["photo.png"]["line"] == ("A long table set for twelve in a garden room, with lanterns strung overhead "
                                         "and a chalkboard menu by the door that lists three courses.")
    assert rows["file.bin"]["thumb"] is False and rows["file.bin"]["line"] == ""
    assert "stored_name" not in rows["photo.png"] and sheet


def test_a_file_whose_words_may_concern_patients_shows_no_picture_and_no_line(room, tmp_path):
    photo = _file(tmp_path, "scan.jpg", "image/jpeg", b"\xff\xd8 invented")
    filestore.save_text(photo, "A patient chart from the clinic.")
    held = _file(tmp_path, "patient claims.png", "image/png")
    rows = {r["name"]: r for r in brain.files(room.store, {})["files"]}
    assert rows["scan.jpg"]["thumb"] is False and rows["scan.jpg"]["line"] == ""
    assert rows["patient claims.png"]["withheld"] is True and rows["patient claims.png"]["thumb"] is False
    assert "line" not in rows["patient claims.png"] and held


def test_a_secret_in_a_files_words_is_masked_in_its_line(room, tmp_path):
    doc = _file(tmp_path, "notes.txt", "text/plain")
    filestore.save_text(doc, "api key sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789 for the venue site")
    line = brain.files(room.store, {})["files"][0]["line"]
    assert "abcdefghijklmnopqrstuvwxyz0123456789" not in line and line

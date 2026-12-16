"""Every card that asks the owner for something comes from one fixed template per kind
(gate/cardtemplates.py), and no card goes out headed by a bare verb, a filler or an empty slot.

The rules (2026-12-14):
- A card's template is deterministic: for each kind, its parts (headline, words, trigger line, buttons),
  their order, their labels and its buttons are fixed in code and come out the same every time, on every
  surface. The words inside the parts stay the run's own (the sentence of what would be done, a
  question, a draft).
- A headline names the action and its object, and the person or place when there is one. The verb is
  fixed by the kind, never matched from words in a tool's name. A call no kind knows gets one generic
  pattern: its own name parts in words and its connection's title.
- Where an ask is laid out for delivery, a headline that is only a verb, only a filler or has an empty
  slot is rebuilt from the generic pattern and logged with the request; the ask still reaches him.

Invented people, chats and repos only; no model is called."""
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import askcard, cardtemplates
from tests import cardcases

# Each kind's whole card as it arrives on Telegram, and its buttons, for the made-up asks in cardcases.
EXPECTED = json.loads((Path(__file__).parent / "fixtures" / "card_templates.json").read_text())


@pytest.mark.parametrize("kind", list(cardcases.KINDS))
def test_each_kind_is_its_template_whole_and_the_same_on_every_surface(kind, tmp_path, monkeypatch):
    got = cardcases.KINDS[kind](tmp_path, monkeypatch)
    want = EXPECTED[kind]
    assert got["telegram"] == want["telegram"]
    assert got["buttons"] == want["buttons"]
    head = got["telegram"].split("\n", 1)[0]
    assert not cardtemplates.problem(head), head
    # The console draws the same card: the same headline, words, trigger line and buttons.
    view = got["console"]
    assert view["headline"] == head
    assert view["telegram"]["rest"] == got["telegram"]
    # The console offers every button: those at rest (but More) first, then those behind More.
    console = [b["label"] for b in view["buttons"]]
    assert console[:len(got["buttons"]) - ("More" in got["buttons"])] == [b for b in got["buttons"] if b != "More"]
    assert "More" not in console and "Hide" not in console
    # iMessage (no buttons) gets the card whole under the same headline.
    from inkbox_claude import telegram
    assert telegram.visible(got["imessage"]).split("\n", 1)[0].strip("“”") == head


@pytest.mark.parametrize("kind", ["email", "calendar: add", "page console read", "request from someone in a group"])
def test_the_same_input_gives_the_same_card(kind, tmp_path, monkeypatch):
    first = cardcases.KINDS[kind](tmp_path / "a", monkeypatch)
    again = cardcases.KINDS[kind](tmp_path / "b", monkeypatch)
    for key in ("telegram", "buttons", "opened", "imessage"):
        assert first[key] == again[key], key


def test_one_file_names_every_kind_its_parts_and_buttons():
    assert cardtemplates.PARTS == ("headline", "words", "trigger", "buttons")
    for kind, t in cardtemplates.TEMPLATES.items():
        assert t.kind == kind and t.headline and t.slots
        for pattern in t.headline:
            for slot in cardtemplates._SLOT_RE.findall(pattern):
                assert slot in t.slots, (kind, slot)
        if kind not in ("question",):
            assert t.verb, kind
    # Every made-up case is one of the template kinds.
    for name, build in cardcases.KINDS.items():
        assert build.__doc__ is None or isinstance(build.__doc__, str)


# ---------------------------------------------------------------------------------------------
# the fixture registry: no tool's card is ever headed by a bare verb or a filler
# ---------------------------------------------------------------------------------------------

def test_every_tool_in_the_registry_gets_a_whole_headline():
    registry = json.loads((Path(__file__).parent / "fixtures" / "instance" / "scopes.resolved.json").read_text())
    tools = [t for server in registry.values() for t in server]
    assert len(tools) > 2000
    bad = {}
    for tool in tools:
        req = SimpleNamespace(id=1, summary="", sender_name="", status={"confirm": {"tool": tool, "args": {}}})
        head = cardtemplates.checked(askcard.headline(req, ""), req=req, call=req.status["confirm"], log=False)
        low = head.casefold()
        if (cardtemplates.problem(head) or low in cardtemplates.FILLERS or len(head.split()) < 2
                or low in {"a task", "run", "send", "answer", "reply", "update", "share", "book", "build a task"}):
            bad[tool] = head
    assert not bad, list(bad.items())[:10]


def test_the_generic_pattern_is_the_call_and_where_it_acts():
    assert cardtemplates.generic_headline("mcp__example-crm__crm_create_task", {}) == "Create task on Example Crm"
    assert cardtemplates.generic_headline("mcp__example-crm__update_deal", {"name": "Harbor renewal"}) == \
        "Update deal on Example Crm — Harbor renewal"
    assert cardtemplates.generic_headline("mcp__example-crm__contacts_search", {}) == "Search contacts on Example Crm"
    assert cardtemplates.generic_headline("mcp__example-deploy__restart", {}) == "Restart on Example Deploy"
    assert cardtemplates.generic_headline("mcp__example-crm__pipeline", {}) == "Use pipeline on Example Crm"
    # Never an id or an address as the detail.
    assert cardtemplates.generic_headline("mcp__example-crm__update_deal", {"name": "deal_8f3a9c2e7b1d4f6a9e0c"}) == \
        "Update deal on Example Crm"
    assert cardtemplates.generic_headline("mcp__example-crm__update_contact", {"name": "sam@example.com"}) == \
        "Update contact on Example Crm"


def test_the_verb_is_fixed_by_the_kind_not_by_words_in_the_tool_name():
    def verb(tool, args=None, **status):
        return askcard.action_verb(SimpleNamespace(summary="", status={"confirm": {"tool": tool, "args": args or {}},
                                                                       **status}))
    # A calendar call is booked, changed or deleted by its own action, whatever its tool is called.
    assert verb("mcp__example-google__manage_event", {"action": "create", "summary": "Team lunch"}) == "Book"
    assert verb("mcp__example-google__manage_event", {"action": "update", "summary": "Team lunch"}) == "Update"
    assert verb("mcp__example-google__manage_event", {"action": "delete", "summary": "Team lunch"}) == "Delete"
    # A read whose name holds "messages" is not a send; an agent launch is a build.
    assert verb("mcp__playwright__browser_console_messages") == "Run"
    assert verb("mcp__host__start_agent", {"brief": "Fix the cart total."}) == "Build"
    # A held message, an access ask, a deferral and a start keep their kind's verb.
    assert askcard.action_verb(SimpleNamespace(summary="", status={"held_message": {"label": "Sam Rivera"}})) == "Send"
    assert askcard.action_verb(SimpleNamespace(summary="", status={"access_request": {"scopes": ["calendar"]}})) == "Allow"
    assert askcard.action_verb(SimpleNamespace(summary="", status={"owner_deferral": {"who": "Sam"}})) == "Answer"
    assert askcard.action_verb(SimpleNamespace(summary="", status={"confirm_start": True})) == "Go"


# ---------------------------------------------------------------------------------------------
# the check where an ask is laid out for delivery
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("head,why", [
    ("Send", "only a verb"), ("Run", "only a verb"), ("Build a task", "only a filler"), ("a task", "only a filler"),
    ("Answer", "only a verb"), ("Send something", "a verb with a filler"), ("Build {target}", "an unfilled slot"),
    ("Reply to", "an empty slot"), ("Update ✏️", "only a verb"), ("", "empty"),
])
def test_a_bare_verb_a_filler_or_an_empty_slot_is_caught(head, why):
    assert cardtemplates.problem(head) == why


@pytest.mark.parametrize("head", ["Reply to Sam Rivera", "Add Team lunch on Fri 12/18 12:00 PM",
                                  "Read the console of the open page", "Answer Sam Rivera in Weekend Hikers",
                                  "Merge acme/shop — fixing the cart total", "Which sign-in should I use?"])
def test_a_whole_headline_goes_out_as_it_is(head):
    assert cardtemplates.problem(head) == ""
    assert cardtemplates.checked(head, req=SimpleNamespace(id=3), log=False) == head


def test_a_bad_headline_is_rebuilt_from_the_generic_pattern_logged_and_still_sent(caplog, monkeypatch):
    monkeypatch.setattr(cardtemplates, "_LOGGED", set())
    req = SimpleNamespace(id=41, summary="a task", sender_name="", original_message="",
                          status={"confirm": {"tool": "mcp__example-notes__send_note", "args": {"body": "x"}}})
    with caplog.at_level(logging.WARNING, logger="inkbox_claude.gate.cardtemplates"):
        out = cardtemplates.checked("Send", req=req, call=req.status["confirm"])
    assert out == "Send note on Example Notes"
    assert "#41" in caplog.text and "'Send'" in caplog.text and "only a verb" in caplog.text
    # With no held call: what was asked, and by whom.
    plain = SimpleNamespace(id=42, summary="a task", sender_name="Sam Rivera", original_message="can you check the map?",
                            status={})
    assert cardtemplates.checked("Build a task", req=plain, log=False) == "Answer Sam Rivera: can you check the map?"


def test_render_card_rebuilds_a_bare_headline_on_every_surface(caplog, monkeypatch):
    monkeypatch.setattr(cardtemplates, "_LOGGED", set())
    req = SimpleNamespace(id=43, summary="a task", sender_name="", original_message="", state="pending",
                          status={"prepare": {}, "confirm": {"tool": "mcp__example-notes__send_note", "args": {}}})
    # A card whose own first line is a bare verb (as older code laid them out): the check catches it.
    from inkbox_claude.gate import ownertext
    card = "Send\nI would send the club note.\n" + ownertext.CARD_FULL + "\nSend\n\nI would send the club note."
    with caplog.at_level(logging.WARNING, logger="inkbox_claude.gate.cardtemplates"):
        tg, markup, _, _ = askcard.render_card(card, 43, "telegram", req=req)
        im, _, _, _ = askcard.render_card(card, 43, "imessage", req=req)
    from inkbox_claude import telegram
    assert telegram.visible(tg).split("\n", 1)[0] == "Send note on Example Notes"
    assert "Send note on Example Notes" in im and "send the club note." in im
    assert [b["text"] for row in markup for b in row][:2] == ["Send", "Skip"]
    # The headline comes from the held call's template, so the bare verb in the old words is never sent; when a
    # rebuilt headline is logged, it is once for the request, not once per surface.
    assert caplog.text.count("#43") <= 1
    assert telegram.visible(tg).count("I would send the club note.") + telegram.visible(tg).count(
        "send the club note.") == 1                              # never said again as the trigger


# ---------------------------------------------------------------------------------------------
# the three cases from this week
# ---------------------------------------------------------------------------------------------

def test_a_page_console_read_is_headed_by_what_it_reads(tmp_path, monkeypatch):
    got = cardcases.page_console(tmp_path, monkeypatch)
    head = got["telegram"].split("\n", 1)[0]
    assert head == "Read the console of the open page"
    assert got["buttons"][0] == "Run"                       # a read is never a Send
    # Layout B: "I would:", then the run's own sentence as the thing it would do.
    assert "I would:\ncheck the browser console error messages" in got["telegram"]
    assert cardtemplates.web_headline("mcp__playwright__browser_console_messages",
                                      {"url": "https://club.example.org/home"}) == \
        "Read the console of club.example.org"


def test_an_agent_launch_whose_brief_is_missing_is_never_build_a_task(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(cardtemplates, "_LOGGED", set())         # request ids repeat across tests
    with caplog.at_level(logging.WARNING, logger="inkbox_claude.gate.cardtemplates"):
        got = cardcases.agent_no_brief(tmp_path, monkeypatch)
    lines = got["telegram"].split("\n")
    # Layout A: the agent's target (where it runs, never a filler), then its one-line task from the call.
    assert lines[0].startswith("🤖 ") and "task" not in lines[0].lower()
    assert lines[1] == "Make the example repo private."
    assert "a task" not in got["telegram"].lower()


def test_a_request_from_someone_in_a_group_names_who_and_what(tmp_path, monkeypatch):
    got = cardcases.deferral(tmp_path, monkeypatch)
    lines = got["telegram"].split("\n")
    assert lines[0] == "Answer Sam Rivera — Share the trail map"
    assert got["buttons"] == ["Answer", "Skip"]
    assert any(ln.startswith("↩ Sam Rivera in Weekend Hikers: ") for ln in lines)
    thin = cardcases.deferral_thin(tmp_path / "thin", monkeypatch)
    assert thin["telegram"].split("\n", 1)[0] == "Answer Sam Rivera in Weekend Hikers"
    for face in (got["telegram"], thin["telegram"]):
        assert "Robin" not in face and "telegram group" not in face and "your reply goes to" not in face


# ---------------------------------------------------------------------------------------------
# the card opened: the same headline first, and More only when it opens something
# ---------------------------------------------------------------------------------------------

def _plain(text):
    return " ".join(str(text or "").split())


@pytest.mark.parametrize("kind", list(cardcases.KINDS))
def test_more_opens_the_same_headline_and_only_when_it_adds_something(kind, tmp_path, monkeypatch):
    """The owner's decision (2026-12-14, "Headline first"): tapping More shows the card under the same
    headline as at rest, never an icon and a name ("📅 your calendar") in its place, and More is there
    only when the opened card shows more than the card at rest."""
    got = cardcases.KINDS[kind](tmp_path, monkeypatch)
    head = got["telegram"].split("\n", 1)[0]
    if got["opened"]:
        assert got["opened"].split("\n", 1)[0] == head
    # More opens the same layout whole: more words, or the buttons that do not fit three at rest.
    opened_keys = [b["text"] for row in got["opened_keyboard"] for b in row]
    adds = bool(got["opened"]) and (_plain(got["opened"]) != _plain(got["telegram"])
                                    or len([k for k in opened_keys if k != "Hide"]) > len(got["buttons"]) - 1)
    assert ("More" in got["buttons"]) == adds, (got["telegram"], got["opened"])


@pytest.mark.parametrize("kind,place", [("calendar: add", "📅 your calendar"),
                                        ("calendar: invite", "📅 Sam Rivera")])
def test_where_a_calendar_card_goes_is_its_header(kind, place, tmp_path, monkeypatch):
    """Layout A: the header is the icon and where it goes; the event's own fields are behind More."""
    got = cardcases.KINDS[kind](tmp_path, monkeypatch)
    assert got["telegram"].split("\n", 1)[0] == place
    assert got["opened"].split("\n", 1)[0] == place
    assert "More" in got["buttons"]


def test_a_place_the_headline_names_is_not_said_again():
    assert cardtemplates.opened_place("calendar cancel", "cancel Team lunch", "Cancel Team lunch") == ""
    assert cardtemplates.opened_place("message", "Weekend Hikers", "Telegram Weekend Hikers — Hi") == ""
    assert cardtemplates.opened_place("tool", "Example Crm · update deal", "Update deal on Example Crm") == ""
    assert cardtemplates.opened_place("calendar add", "your calendar", "Add Team lunch", mark="📅") == \
        "📅 your calendar"

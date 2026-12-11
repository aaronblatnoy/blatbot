"""The console's whole-message read: full text of listed inbox/outbox rows, patient-data
text withheld, credentials masked. Read only."""
from inkbox_claude.console import api
from inkbox_claude.gate.store import Store


def test_message_texts_return_whole_text_withhold_phi_mask_secrets(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    long = " ".join(f"Sentence number {i} says something plain." for i in range(40))
    a = store.insert_inbox_event("c1", "tg", "e1", "telegram", long, {})
    b = store.insert_inbox_event("c1", "tg", "e2", "telegram", "The patient's claim was denied.", {})
    c = store.add_outbox("c1", "t", "telegram", long + " Done.", {}, "reply")
    d = store.add_outbox("c1", "t", "telegram", "token sk-abcdefghijklmnopqrstuvwxyz0123456789 here", {}, "reply")
    got = api.message_texts(store, [a, b], [c, d])
    assert got["in"][str(a)] == long
    assert got["in"][str(b)] == "[withheld]"
    assert got["out"][str(c)].endswith("Done.") and len(got["out"][str(c)]) > 240
    assert "sk-abcdef" not in got["out"][str(d)]


def test_message_texts_are_bounded_and_unknown_ids_are_absent(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    got = api.message_texts(store, list(range(1, 1000)), [99999])
    assert got == {"in": {}, "out": {}}


def test_lists_say_how_long_the_whole_message_is(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    store.insert_inbox_event("c1", "tg", "e1", "telegram", "x" * 500, {})
    store.add_outbox("c1", "t", "telegram", "y" * 300, {}, "reply")
    assert api.inbox_view(store)["lanes"][0]["events"][0]["chars"] == 500
    assert api.outbox_view(store)["rows"][0]["chars"] == 300

def test_list_previews_keep_their_line_breaks(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    card = "⚙ Host · admin show access\nI would show the access settings.\n\n\n\n↩ Install   chrome · 9:47 PM"
    store.insert_inbox_event("c1", "tg", "e1", "telegram", card, {})
    store.add_outbox("c1", "t", "telegram", card, {}, "approval")
    want = "⚙ Host · admin show access\nI would show the access settings.\n\n↩ Install chrome · 9:47 PM"
    assert api.inbox_view(store)["lanes"][0]["events"][0]["preview"] == want
    assert api.outbox_view(store)["rows"][0]["preview"] == want


def test_inbox_names_who_said_a_group_message_and_what_it_replies_to(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    tag = "[telegram group: Team | from: {} | your reply goes to the whole group; answer only what was asked of you]\n"
    store.insert_inbox_event("tg:-1", "tg", "e1", "telegram", tag.format("Sean Parnell") + "hi how is your day", {})
    store.insert_inbox_event("tg:-1", "tg", "e2", "telegram", tag.format("Aaron Blatnoy") + "lighting a fire", {})
    reply = ("--- THE MESSAGE THIS REPLIES TO: Blatbot (a bot) ---\n1/6 Prospecting emails going out.\nMore of the card\n"
             "--- END OF THE REPLIED-TO MESSAGE ---\npush this")
    store.insert_inbox_event("tg:1", "tg", "e3", "telegram", reply, {}, lane="owner")
    events = {e["preview"]: e for lane in api.inbox_view(store)["lanes"] for e in lane["events"]}
    sean = events["hi how is your day"]
    assert sean["from"] == "Sean Parnell" and sean["own"] is False
    mine = events["lighting a fire"]
    assert mine["from"] == "" and mine["own"] is True
    assert events["push this"]["quote"] == "1/6 Prospecting emails going out."


def test_outbox_says_how_a_thread_draws_each_row(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    store.add_outbox("c1", "t", "telegram", "Draft: hello", {}, "approval")
    store.add_outbox("c1", "quiet:x", "quiet", "A note kept, not sent", {}, "proactive")
    store.add_outbox("c1", "t", "telegram", "Sure.", {}, "reply")
    got = {r["preview"]: r["shown_as"] for r in api.outbox_view(store)["rows"]}
    assert got == {"Draft: hello": "ask", "A note kept, not sent": "quiet", "Sure.": "message"}


def test_the_owner_short_name_in_a_group_is_the_owner(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    tag = "[telegram group: Team | from: {} | your reply goes to the whole group]\n"
    store.insert_inbox_event("tg:-1", "tg", "e1", "telegram", tag.format("Aaron B") + "circulate the notes", {})
    store.insert_inbox_event("tg:-1", "tg", "e2", "telegram", tag.format("Aaron Smith") + "not him", {})
    events = {e["preview"]: e for lane in api.inbox_view(store)["lanes"] for e in lane["events"]}
    assert events["circulate the notes"]["own"] is True
    assert events["not him"]["own"] is False and events["not him"]["from"] == "Aaron Smith"


def test_the_owner_number_in_a_group_is_the_owner(tmp_path, monkeypatch):
    monkeypatch.setenv("INKBOX_APPROVER_PHONE", "+1 (407) 555-0100")
    store = Store(str(tmp_path / "t.db"))
    tag = "[inkbox:group_whatsapp conversation_id=abc from={}]\n"
    store.insert_inbox_event("whatsapp:g", "wa", "e1", "whatsapp", "[whatsapp group: G | from: +14075550100]\nmine", {})
    store.insert_inbox_event("whatsapp:g", "wa", "e2", "whatsapp", "[whatsapp group: G | from: +14075550199]\nnot mine", {})
    events = {e["preview"]: e for lane in api.inbox_view(store)["lanes"] for e in lane["events"]}
    assert events["mine"]["own"] is True
    assert events["not mine"]["own"] is False


def test_a_run_failure_in_raw_words_comes_with_its_one_plain_line(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    raw = ("Dev work failed: could not clone aaronblatnoy/corgi-crm: ERROR: Repository not found. fatal: Could not read from "
           "remote repository. Please make sure you have the correct access rights and the repository exists. (tmux blatbot-dev-1044)")
    store.add_outbox("c1", "t", "telegram", raw, {}, "reply")
    store.add_outbox("c1", "t", "telegram", "Sure, I sent it. The build failed earlier but a retry worked.", {}, "reply")
    rows = {r["preview"][:12]: r for r in api.outbox_view(store)["rows"]}
    assert rows["Dev work fai"]["failed_line"] == "Could not open that repository."
    assert rows["Sure, I sent"]["failed_line"] == ""

def test_a_group_sender_known_only_by_number_shows_the_contacts_name_or_nothing(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    store.set_trust("+14075550142", person="+14075550142", role="general")
    pid = next(r for r in store.list_people() if any(c.get("value") for c in r["contacts"]))["id"]
    store.apply_contact_name(pid, "Dana Reyes", ["phone:+14075550142"])
    tag = "[whatsapp group: G | from: {}]\n"
    store.insert_inbox_event("whatsapp:g", "wa", "e1", "whatsapp", tag.format("+14075550142") + "known number", {})
    store.insert_inbox_event("whatsapp:g", "wa", "e2", "whatsapp", tag.format("+14075550777") + "unknown number", {})
    events = {e["preview"]: e for lane in api.inbox_view(store)["lanes"] for e in lane["events"]}
    assert events["known number"]["from"] == "Dana Reyes" and events["known number"]["own"] is False
    assert events["unknown number"]["from"] == "" and events["unknown number"]["own"] is False
    assert store.name_for_phone("+14075550777") == "" and store.name_for_phone("(407) 555-0142") == "Dana Reyes"

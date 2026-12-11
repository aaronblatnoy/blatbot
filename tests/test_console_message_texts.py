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

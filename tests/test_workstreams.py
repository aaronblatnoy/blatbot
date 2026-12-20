"""Workstreams (gate/workstreams.py) and their console read (console/workstreams.py)."""
import asyncio

import pytest

from inkbox_claude.console import workstreams as console_ws
from inkbox_claude.gate import workstreams as ws
from inkbox_claude.gate.store import Store

RULES_YAML = """
fallback: Personal
streams:
  - name: Blatbot
    titles: [feed updates]
  - name: Lakeside Quant
    words: [tradewind]
    chats: [Lakeside QUANT]
  - name: Lakeside
    words: [lakeside, coffee chat]
  - name: Brightpath
    words: [brightpath, visa]
    chats: [Fellowship]
"""


@pytest.fixture
def rules(tmp_path, monkeypatch):
    path = tmp_path / "rules.yaml"
    path.write_text(RULES_YAML)
    monkeypatch.setenv("WORKSTREAM_RULES", str(path))
    monkeypatch.setenv("WORKSTREAMS", "1")
    monkeypatch.setenv("WORKSTREAM_MODEL", "0")
    ws._RULES_CACHE.clear()
    return ws.load_rules()


def test_rules_sort_by_words_then_chat_then_the_task_before(rules):
    assert ws.guess("Book Lakeside coffee chat with Dana", "", rules) == "Lakeside"
    assert ws.guess("Source more Tradewind data for the Lakeside dashboard", "", rules) == "Lakeside Quant"
    assert ws.guess("what do you think of the pitch", "Fellowship", rules) == "Brightpath"
    assert ws.guess("[telegram group: Fellowship | from: A | your reply goes to the whole group] hi", "", rules) == "Brightpath"
    assert ws.guess("try again", "", rules, previous="Lakeside") == "Lakeside"
    assert ws.guess("Find good lunch spots near school", "", rules) == "Personal"
    assert ws.guess("Feed updates", "", rules) == "Blatbot"
    assert ws.guess("check this", "", rules, said="it is about a visa for him") == "Brightpath"


def test_names_are_plain_and_never_a_bucket():
    assert ws.valid_name("Lakeside Quant")
    assert not ws.valid_name("Misc")
    assert not ws.valid_name("one two three four")
    assert not ws.valid_name("ab12cd34ef56")


def test_new_task_gets_a_workstream_by_rule_and_it_is_stored(tmp_path, rules):
    store = Store(str(tmp_path / "g.db"))
    t = store.create_task("Book Lakeside coffee chat with Dana")
    wid, by = ws.task_workstream(store, t["id"])
    assert ws.by_id(store, wid)["name"] == "Lakeside" and by == "rule"
    assert console_ws.task_workstreams(store, [t["id"]]) == {t["id"]: "Lakeside"}


def test_a_hand_move_is_never_undone_by_the_model(tmp_path, rules, monkeypatch):
    store = Store(str(tmp_path / "g.db"))
    t = store.create_task("Book Lakeside coffee chat with Dana")
    ws.move_task(store, t["id"], "Brightpath")
    monkeypatch.setenv("WORKSTREAM_MODEL", "1")

    async def fake(system, prompt):
        return '{"workstream": "Lakeside"}'
    monkeypatch.setattr("inkbox_claude.gate.prepare.ask_model", fake)
    assert asyncio.run(ws.refine(store, t["id"], "Book Lakeside coffee chat with Dana")) == ""
    wid, by = ws.task_workstream(store, t["id"])
    assert ws.by_id(store, wid)["name"] == "Brightpath" and by == "owner"


def test_model_names_a_new_workstream_but_never_misc_and_never_sees_patient_data(tmp_path, rules, monkeypatch):
    store = Store(str(tmp_path / "g.db"))
    monkeypatch.setenv("WORKSTREAM_MODEL", "1")
    seen = []

    async def fake(system, prompt):
        seen.append(prompt)
        return '{"workstream": "Ops Class"}'
    monkeypatch.setattr("inkbox_claude.gate.prepare.ask_model", fake)
    t = store.create_task("Read the L.L. Bean case")
    assert asyncio.run(ws.refine(store, t["id"], "Read the L.L. Bean case", "Someone")) == "Ops Class"
    assert ws.by_id(store, ws.task_workstream(store, t["id"])[0])["name"] == "Ops Class"

    async def misc(system, prompt):
        return '{"workstream": "Misc"}'
    monkeypatch.setattr("inkbox_claude.gate.prepare.ask_model", misc)
    t2 = store.create_task("Something else entirely")
    assert asyncio.run(ws.refine(store, t2["id"], "Something else entirely")) == ""
    before = len(seen)
    t3 = store.create_task("The patient's claim was denied")
    assert asyncio.run(ws.refine(store, t3["id"], "The patient's claim was denied")) == ""
    assert len(seen) == before


def test_backfill_assigns_every_task_and_goal(tmp_path, rules):
    store = Store(str(tmp_path / "g.db"))
    monkey_off = ws.enabled
    a = store.create_task("Book Lakeside coffee chat")
    b = store.create_task("Visa question for Brightpath")
    with store._lock:
        store._db.execute("UPDATE tasks SET workstream_id = NULL, workstream_by = NULL")
        store._db.commit()
    from inkbox_claude.gate import goals
    goals._ensure(store)
    gid = goals._insert(store, "INSERT INTO goals(title, outcome, created_at, updated_at) VALUES(?,?,?,?)",
                        ("Keep the visa rules current", "current", 1.0, 1.0))
    out = ws.backfill(store)
    assert out["tasks"] == 2 and out["goals"] == {gid: "Brightpath"}
    assert console_ws.task_workstreams(store, [a["id"], b["id"]]) == {a["id"]: "Lakeside", b["id"]: "Brightpath"}
    assert monkey_off()


def test_console_listing_thread_rename_move_archive(tmp_path, rules):
    store = Store(str(tmp_path / "g.db"))
    t = store.create_task("Book Lakeside coffee chat with Dana")
    store.task_event(t["id"], "inbound", "Can you book a coffee chat with Dana? token sk-abcdefghijklmnopqrstuvwxyz0123456789", chat_id="tg:1")
    store.task_event(t["id"], "request", "Book it [scopes: calendar] internal brief", chat_id="tg:1")
    store.task_event(t["id"], "outbound", "To Robin on Telegram: Booked for 3 PM.", chat_id="tg:1")
    store.task_event(t["id"], "inbound", "The patient's claim was denied.", chat_id="tg:1")
    listing = console_ws.listing(store)
    assert [w["name"] for w in listing["workstreams"]] == ["Lakeside"]
    assert listing["workstreams"][0]["state"] in ("quiet", "waiting", "running")
    th = console_ws.thread(store, "Lakeside")
    texts = [i["text"] for i in th["items"]]
    assert any("Booked for 3 PM." == x for x in texts)
    assert not any("internal brief" in x for x in texts)          # the run's own brief never shows
    assert not any("sk-abcdef" in x for x in texts)                # credentials masked
    assert "[withheld]" in texts                                   # patient data withheld
    assert th["sessions"][0]["id"] == t["id"]
    assert console_ws.rename(store, {"name": "Lakeside", "to": "Lakeside HVC"})["name"] == "Lakeside HVC"
    assert console_ws.move(store, {"session": t["id"], "to": "Brightpath"})["name"] == "Brightpath"
    assert console_ws.thread(store, "Brightpath")["sessions"][0]["id"] == t["id"]
    assert console_ws.archive(store, {"name": "Lakeside HVC"})["archived"] is True
    assert "Lakeside HVC" not in [w["name"] for w in console_ws.listing(store)["workstreams"]]
    from inkbox_claude.console.api import ValidationError
    with pytest.raises(ValidationError):
        console_ws.rename(store, {"name": "Brightpath", "to": "Misc"})


def test_off_by_switch_leaves_tasks_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSTREAMS", "0")
    store = Store(str(tmp_path / "g.db"))
    t = store.create_task("Book Lakeside coffee chat")
    assert "workstream_id" not in t or t.get("workstream_id") is None


def test_a_session_read_names_its_workstream(tmp_path, rules):
    from inkbox_claude.console import api
    store = Store(str(tmp_path / "g.db"))
    t = store.create_task("Book Lakeside coffee chat with Dana")
    assert api.task(store, t["id"])["workstream"] == "Lakeside"


def test_console_thread_started_from_console_keeps_only_sessions_first_asked_there(tmp_path, rules):
    store = Store(str(tmp_path / "g.db"))

    def ask(task_id, mode):
        store.create_request(chat_id="c", sender="owner", sender_name="Owner", mode=mode, subject="",
                             original_message="x", summary="x", scopes=[], prompt="x", state="done", task_id=task_id)

    typed = store.create_task("Book Lakeside coffee chat with Dana")
    ask(typed["id"], "console")
    store.task_event(typed["id"], "inbound", "Typed in the console", chat_id="owner", mode="console")
    elsewhere = store.create_task("Lakeside coffee chat follow up")
    ask(elsewhere["id"], "telegram")
    store.task_event(elsewhere["id"], "inbound", "Asked on Telegram", chat_id="tg:1")

    th = console_ws.thread(store, "Lakeside", "console")
    assert [s["id"] for s in th["sessions"]] == [typed["id"]]
    assert [i["text"] for i in th["items"]] == ["Typed in the console"]
    assert len(console_ws.thread(store, "Lakeside")["sessions"]) == 2


def test_conversations_are_the_workstreams_the_owner_made_by_hand(tmp_path, rules):
    store = Store(str(tmp_path / "g.db"))
    t = store.create_task("Book Lakeside coffee chat with Dana")          # the rules make "Lakeside" on their own
    assert [w["name"] for w in console_ws.listing(store)["workstreams"]] == ["Lakeside"]
    assert console_ws.listing(store, manual_only=True)["workstreams"] == []
    assert console_ws.create(store, {"name": "Trip planning"})["name"] == "Trip planning"
    assert [w["name"] for w in console_ws.listing(store, manual_only=True)["workstreams"]] == ["Trip planning"]
    from inkbox_claude.console.api import ValidationError
    with pytest.raises(ValidationError):
        console_ws.create(store, {"name": "Misc"})
    assert t["id"]


"""The to-do log (gate/todos.py) and its console read (console/todos.py): one entry per thing that needs doing,
in exactly one of the owner's workstreams, filled from what the assistant already knows. A throwaway store,
the made-up workstreams of tests/fixtures/instance/private/todos.yaml, and made-up names only."""
from __future__ import annotations

import json
import time

import pytest

from inkbox_claude.console import todos as console_todos
from inkbox_claude.gate import goals, todos
from inkbox_claude.gate import workstreams as ws
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.store import Store


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSTREAMS", "1")
    monkeypatch.setenv("WORKSTREAM_MODEL", "0")
    monkeypatch.setenv("WORKSTREAM_RULES", str(tmp_path / "no-rules.yaml"))
    monkeypatch.setenv("TODO_LOG", "1")
    ws._RULES_CACHE.clear()
    return Store(str(tmp_path / "gate.db"))


def _task(store, title, workstream="", *, state="open"):
    tid = int(store.create_task(title, [])["id"])
    if workstream:
        ws.set_task(store, tid, workstream, "rule", force=True)
    if state != "open":
        with store._lock:
            store._db.execute("UPDATE tasks SET state=? WHERE id=?", (state, tid))
            store._db.commit()
    return tid


def _ask(store, tid, text, state="running", *, owner=True, status=None):
    req = store.create_request(
        chat_id=OWNER_THREAD if owner else "tg:555", sender="Robin" if owner else "555",
        sender_name="Robin Vale" if owner else "Sam Lee", mode="telegram", subject="", original_message=text,
        summary=text, scopes=[], prompt=text, state=state, task_id=tid)
    if status is not None:
        store.set_state(req.id, state, status=status)
    return req.id


def _set(store, rid, state, **status):
    store.set_state(rid, state, status=status or None)


def test_an_ask_being_worked_is_one_entry_in_its_workstream(store):
    tid = _task(store, "Draft the quarterly report outline", "Work")
    _ask(store, tid, "draft the quarterly report outline for Monday")
    out = todos.sync(store)
    assert len(out["created"]) == 1
    rows = todos.entries(store, "Work")
    assert len(rows) == 1 and rows[0]["state"] == "doing" and rows[0]["path"] == "bot"
    assert rows[0]["origin"]["surface"] == "Telegram"
    # The next sync (and the one after) brings the same entry up to date; never a second one.
    todos.sync(store)
    todos.sync(store)
    assert len(todos.entries(store, None)) == 1


def test_a_plain_question_that_was_answered_is_not_a_todo(store):
    tid = _task(store, "What time is the seminar", "School")
    rid = _ask(store, tid, "what time is the seminar tomorrow?")
    _set(store, rid, "running")
    assert todos.sync(store)["created"] == []


def test_another_persons_ask_waiting_on_his_yes_is_his(store):
    tid = _task(store, "Share the club budget sheet", "Club")
    _ask(store, tid, "please share the club budget sheet", "pending", owner=False,
         status={"confirm": {"tool": "x", "about": ["Sam Lee"]}})
    todos.sync(store)
    (e,) = todos.entries(store, "Club")
    assert (e["state"], e["path"]) == ("waiting", "owner")
    assert e["card_request_id"] is not None          # its own card exists already: nothing to forward


def test_a_suggestion_he_says_yes_to_stays_one_entry(store):
    from inkbox_claude.gate import suggestions
    shared = _task(store, suggestions.SHARED_TASK_TITLE)
    sid = _ask(store, shared, "Draft the homework summary for the seminar", "suggested",
               status={"suggestion_id": 0})
    todos.sync(store)
    (e,) = todos.entries(store, None)
    assert e["source"] == "request" and e["workstream"] == "School" and e["state"] == "waiting"
    # His yes: the request moves to a new task of its own and runs; the log keeps the one entry.
    tid = _task(store, "Draft the homework summary", "School")
    store.link_request_task(sid, tid)
    _set(store, sid, "running")
    todos.sync(store)
    rows = todos.entries(store, None)
    assert len(rows) == 1 and rows[0]["id"] == e["id"] and rows[0]["task_id"] == tid and rows[0]["state"] == "doing"
    # Done: it leaves the list and stays in the log.
    _set(store, sid, "done")
    with store._lock:
        store._db.execute("UPDATE tasks SET state='done' WHERE id=?", (tid,))
        store._db.commit()
    todos.sync(store)
    assert todos.entries(store, None) == []
    (logged,) = todos.entries(store, "School", closed=True)
    assert logged["id"] == e["id"] and logged["closed_by"] == "work"


def test_goal_steps_are_entries_that_depend_on_the_steps_before(store):
    goals._ensure(store)
    work = ws.get_or_create(store, "Work")
    plan = [{"id": "a", "text": "Collect the sales figures", "kind": "read", "after": [], "state": "done", "done": True},
            {"id": "b", "text": "Write the quarterly summary", "kind": "read", "after": ["a"], "state": "todo"},
            {"id": "c", "text": "Send the summary to the board", "kind": "action", "after": ["b"], "state": "todo"}]
    now = time.time()
    with store._lock:
        store._db.execute("INSERT INTO goals(title, outcome, status, checklist_json, created_at, updated_at, workstream_id) "
                          "VALUES(?,?,?,?,?,?,?)", ("Quarter closed", "The quarter is closed", "active",
                                                    json.dumps(plan), now, now, int(work["id"])))
        store._db.commit()
    todos.sync(store)
    rows = {e["title"]: e for e in todos.view(store, "Work")}
    assert set(rows) == {"Write the quarterly summary", "Send the summary to the board"}
    assert rows["Write the quarterly summary"]["path"] == "bot"
    assert rows["Send the summary to the board"]["path"] == "owner"        # an action step needs his yes
    assert [d["title"] for d in rows["Send the summary to the board"]["depends_on"]] == ["Write the quarterly summary"]


def test_coursework_goes_to_its_source_workstream_and_closes_when_submitted(store):
    now = time.time()
    with store._lock:
        store._db.execute("INSERT INTO school_items(item_key, state, due_at, updated_at, detail_json) VALUES(?,?,?,?,?)",
                          ("assignment:1", "watch", now + 86400, now, json.dumps({"title": "Problem set 4", "course": "Stats"})))
        store._db.commit()
    todos.sync(store)
    (e,) = todos.entries(store, "School")
    assert (e["path"], e["state"], e["source"]) == ("owner", "todo", "school")
    with store._lock:
        store._db.execute("UPDATE school_items SET state='submitted' WHERE item_key='assignment:1'")
        store._db.commit()
    todos.sync(store)
    assert todos.entries(store, "School") == [] and len(todos.entries(store, "School", closed=True)) == 1


def test_lists_are_siloed(store):
    a = _task(store, "Prepare the problem set notes", "School")
    _ask(store, a, "prepare the problem set notes")
    b = _task(store, "Draft the investor update", "Venture")
    _ask(store, b, "draft the investor update")
    todos.sync(store)
    school = todos.view(store, "School")
    assert [e["title"] for e in school] == ["Prepare the problem set notes"]
    assert all(e["workstream"] == "School" for e in school)
    assert "investor" not in todos.context_for(store, "School")
    assert "problem set" not in todos.context_for(store, "Venture")
    shown = console_todos.workstream(store, "school")
    assert shown["name"] == "School" and [e["title"] for e in shown["entries"]] == ["Prepare the problem set notes"]


def test_an_entry_the_code_cannot_place_goes_to_the_holding_list(store):
    a = _task(store, "Renew the parking permit", "Errands")
    _ask(store, a, "renew the parking permit")
    b = _task(store, "Fix the assistant's own dashboard", "Assistant")    # a line of work that is not logged
    _ask(store, b, "fix the dashboard layout")
    todos.sync(store)
    held = todos.entries(store, todos.UNSORTED)
    assert [e["title"] for e in held] == ["Renew the parking permit"]
    assert len(todos.entries(store, None)) == 1
    assert [w["name"] for w in todos.listing(store)["workstreams"]] == ["School", "Work", "Venture", "Club", "Unsorted"]
    # He moves it; the sync never moves it back.
    moved = console_todos.move(store, {"id": held[0]["id"], "to": "Club"})
    assert moved["workstream"] == "Club"
    todos.sync(store)
    assert [e["title"] for e in todos.entries(store, "Club")] == ["Renew the parking permit"]


def test_checked_off_leaves_the_list_and_stays_in_the_log(store):
    a = _task(store, "Outline the club newsletter", "Club")
    _ask(store, a, "outline the club newsletter")
    todos.sync(store)
    (e,) = todos.entries(store, "Club")
    assert console_todos.done(store, {"id": e["id"]})["ok"]
    todos.sync(store)
    assert todos.entries(store, "Club") == []
    (logged,) = todos.entries(store, "Club", closed=True)
    assert logged["closed_by"] == "owner"


def test_the_backfill_logs_what_is_open_and_nothing_finished(store):
    a = _task(store, "Compile the seminar reading list", "Seminar")
    _ask(store, a, "compile the seminar reading list", "failed")
    b = _task(store, "Book the club room", "Club", state="done")
    rid = _ask(store, b, "book the club room for Thursday", "done")
    assert rid
    out = todos.sync(store)
    assert len(out["created"]) == 1
    (e,) = todos.entries(store, None)
    assert e["workstream"] == "School" and e["state"] == "todo" and e["forwarded"] == "backfill"


def test_the_dry_run_writes_nothing(store):
    a = _task(store, "Draft the quarterly report", "Work")
    _ask(store, a, "draft the quarterly report")
    out = todos.dry_run(store)
    assert out["workstreams"]["Work"] == {"open": 1, "by the assistant": 1, "forwarded": 0, "waiting on him": 0}
    assert set(out["workstreams"]) >= {"School", "Work", "Venture", "Club", "Unsorted"}
    with store._lock:
        assert store._db.execute("SELECT name FROM sqlite_master WHERE name='todos'").fetchone() is None


def test_each_job_of_one_email_is_named_by_its_own_work(store):
    """One email that asks for several jobs: each job is its own request under the summary of the whole, and each
    entry says which job it is; the reply's own card keeps the words of the whole."""
    from inkbox_claude.gate import readycard, suggestions
    shared = _task(store, suggestions.SHARED_TASK_TITLE)
    whole = "Build the setup package for the club site with a server and a sign in page"
    jobs = ["Set up the server for the club site", "Connect the sign in page for the club site"]

    def card(**own):
        # The jobs of one email are rows of their own with the same words (the store makes each from the first).
        req, made = store.create_request_once(
            chat_id=OWNER_THREAD, sender="Robin", sender_name="Robin Vale", mode="telegram", subject="",
            original_message=whole, summary=whole, scopes=[], prompt=whole, state="pending", task_id=shared,
            bypass_dedupe=True)
        assert made
        store.put_status(req.id, "prepare", {"kind": "reply", "task": whole, **own})
        return req.id

    rids = [card(**{readycard.WORK_CARD: True, readycard.ASKED: job}) for job in jobs]
    reply = card()
    todos.sync(store)
    titles = {e["request_id"]: e["title"] for e in todos.entries(store, None)}
    assert [titles[r] for r in rids] == jobs
    assert titles[reply] == whole
    assert len(set(titles.values())) == 3


def test_an_entry_logged_under_the_whole_takes_the_name_of_its_job(store):
    """An entry logged before its request was known to be one job of several is renamed at the next sync: the same
    entry, never a second one."""
    from inkbox_claude.gate import readycard, suggestions
    shared = _task(store, suggestions.SHARED_TASK_TITLE)
    whole = "Build the setup package for the club site with a server and a sign in page"
    rid = _ask(store, shared, whole, "pending", status={"prepare": {"kind": "reply", "task": whole}})
    todos.sync(store)
    (e,) = todos.entries(store, None)
    assert e["title"] == whole
    store.put_status(rid, "prepare", {"kind": "reply", "task": whole, readycard.WORK_CARD: True,
                                      readycard.ASKED: "Set up the server for the club site"})
    todos.sync(store)
    (again,) = todos.entries(store, None)
    assert again["id"] == e["id"] and again["title"] == "Set up the server for the club site"
    todos.sync(store)
    assert [x["title"] for x in todos.entries(store, None)] == ["Set up the server for the club site"]

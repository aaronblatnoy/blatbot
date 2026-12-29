"""The to-do list reads its tasks' metadata (gate/todos.py with gate/task.py): what cannot wait comes first, each
entry says its deadline, priority and age, he sets them in his own words, and the list can be counted. A throwaway
store, the made-up workstreams of tests/fixtures/instance/private/todos.yaml, and made-up names only."""
from __future__ import annotations

import json
import time
from datetime import datetime

import pytest

from inkbox_claude.console import api
from inkbox_claude.console import todos as console_todos
from inkbox_claude.gate import chatreply, settings, todos
from inkbox_claude.gate import workstreams as ws
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.store import Store
from tests.test_owner_channel import build

DAY = 86400.0


@pytest.fixture(autouse=True)
def _world(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKSTREAMS", "1")
    monkeypatch.setenv("WORKSTREAM_MODEL", "0")
    monkeypatch.setenv("WORKSTREAM_RULES", str(tmp_path / "no-rules.yaml"))
    monkeypatch.setenv("TODO_LOG", "1")
    ws._RULES_CACHE.clear()
    yield
    settings.bind(None)
    settings.invalidate()


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "gate.db"))


def _worked(store, title, workstream="Work"):
    """A task being worked, and its one entry."""
    tid = int(store.create_task(title, [])["id"])
    ws.set_task(store, tid, workstream, "rule", force=True)
    store.create_request(chat_id=OWNER_THREAD, sender="Robin", sender_name="Robin Vale", mode="telegram", subject="",
                         original_message=title, summary=title, scopes=[], prompt=title, state="running", task_id=tid)
    todos.sync(store)
    (entry,) = [e for e in todos.entries(store, None) if e.get("task_id") == tid]
    return tid, int(entry["id"])


def _titles(store, workstream):
    return [e["title"] for e in todos.view(store, workstream)]


class Session:
    def __init__(self, group=False):
        self.group, self.mode, self.said = group, "telegram", []

    def in_group(self):
        return self.group

    async def send_to_sender(self, text, role="", extra_meta=None):
        self.said.append(text)
        return True


def test_with_nothing_set_the_order_is_the_old_one(store):
    for text in ("Outline the newsletter", "Book the hall", "Order the shirts"):
        todos.add(store, text, "club")
        time.sleep(0.002)
    assert _titles(store, "Club") == ["Order the shirts", "Book the hall", "Outline the newsletter"]
    assert all((e["priority"], e["deadline"], e["overdue"], e["tags"]) == ("normal", None, False, [])
               for e in todos.view(store, "Club"))


def test_what_cannot_wait_comes_first(store):
    now = time.time()
    ids = {}
    for text in ("Low", "Plain", "High", "Soon", "Later", "Urgent", "Late", "Later still"):
        ids[text] = int(todos.add(store, f"{text} thing", "club")["id"])
        time.sleep(0.002)
    todos.set_meta(store, ids["Low"], priority="low")
    todos.set_meta(store, ids["High"], priority="high")
    todos.set_meta(store, ids["Urgent"], priority="urgent")
    todos.set_meta(store, ids["Soon"], due_at=now + DAY)
    todos.set_meta(store, ids["Later"], due_at=now + 9 * DAY)
    todos.set_meta(store, ids["Late"], due_at=now - 3 * DAY)
    todos.set_meta(store, ids["Later still"], due_at=now - 1 * DAY)
    got = [t.replace(" thing", "") for t in _titles(store, "Club")]
    assert got == ["Late", "Later still", "Urgent", "Soon", "High", "Later", "Plain", "Low"]
    late = next(e for e in todos.view(store, "Club") if e["id"] == ids["Late"])
    assert late["overdue"] and todos.marks(late) == " · overdue 3d"


def test_an_entry_reads_its_tasks_metadata(store):
    tid, eid = _worked(store, "Draft the quarterly report outline")
    store.set_task_meta(tid, priority="high", due_at=time.time() + DAY, tags=["board"])
    (e,) = todos.view(store, "Work")
    assert (e["priority"], e["tags"], e["overdue"]) == ("high", ["board"], False) and e["deadline"]
    assert todos.marks(e) == " · due tomorrow · high" and e["open_days"] == 0
    # Set on the entry, it lands on the task: one place holds it.
    todos.set_meta(store, eid, priority="urgent", due_at=None)
    assert store.get_task(tid).meta == {"priority": "urgent", "tags": ["board"]}
    assert todos.get(store, eid)["item"] == {}


def _row(store, eid, **cols):
    with store._lock:
        store._db.execute("UPDATE todos SET " + ", ".join(f"{k} = ?" for k in cols) + " WHERE id = ?", (*cols.values(), eid))
        store._db.commit()


def test_only_a_real_deadline_is_read_as_one(store):
    past = time.time() - DAY
    # An ask's follow-up time, and the time a message arrived or a meeting starts, are not deadlines.
    tid, ask = _worked(store, "Chase the venue")
    _row(store, ask, due_at=past)
    arrived = int(todos.add(store, "Sam: can you send the figures", "club")["id"])
    _row(store, arrived, source="feed", due_at=past, item_json=json.dumps({"source": "work_chat", "item": {"when": "2027-01-01"}}))
    # An assignment's, a promise's, and a watched item's own due date are.
    homework = int(todos.add(store, "Problem set 4", "school")["id"])
    _row(store, homework, source="school", due_at=past)
    dated = int(todos.add(store, "Renew the room booking", "club")["id"])
    _row(store, dated, source="feed", due_at=time.time(), item_json=json.dumps({"item": {"due_date": "2020-01-02T00:00:00Z"}}))
    got = {e["id"]: e for ws_ in ("Work", "Club", "School") for e in todos.view(store, ws_)}
    assert [got[i]["overdue"] for i in (ask, arrived, homework, dated)] == [False, False, True, True]
    assert got[ask]["deadline"] is None and got[arrived]["deadline"] is None
    assert [e["id"] for e in todos.view(store, "Club")][0] == dated


def test_a_wrong_value_or_field_changes_nothing(store):
    eid = int(todos.add(store, "Book the hall", "club")["id"])
    for bad in ({"priority": "asap"}, {"due_at": "soon"}, {"tags": ["x"]}, {}):
        with pytest.raises(ValueError):
            todos.set_meta(store, eid, **bad)
    todos.check_off(store, eid)
    with pytest.raises(ValueError):
        todos.set_meta(store, eid, priority="high")
    assert todos.get(store, eid)["item"] == {"run": "Book the hall"}


def test_a_day_in_his_words(monkeypatch):
    now = datetime(2027, 3, 3, 10, 0, tzinfo=chatreply._local(0, "").tzinfo).timestamp()    # a Wednesday
    day = lambda words: (lambda at: at and chatreply._local(at, "").strftime("%Y-%m-%d %H:%M"))(todos.when_day(words, now))  # noqa: E731
    assert day("today") == "2027-03-03 23:59" and day("Tomorrow") == "2027-03-04 23:59"
    assert day("wednesday") == "2027-03-03 23:59" and day("fri") == "2027-03-05 23:59" and day("Tuesday") == "2027-03-09 23:59"
    assert day("3/12") == "2027-03-12 23:59" and day("Jan 4") == "2028-01-04 23:59" and day("2027-04-01") == "2027-04-01 23:59"
    for not_a_day in ("soon", "friday can you draft it", "next week", "the 5th", ""):
        assert day(not_a_day) is None


@pytest.mark.asyncio
async def test_he_sets_a_deadline_and_a_priority_in_his_own_words(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    eid = int(todos.add(m.store, "Outline the club newsletter", "club")["id"])
    todos.add(m.store, "Collect the problem set answers", "school")
    s = Session()
    assert await todos.handle_chat(m, s, "the club newsletter is due tomorrow")
    assert s.said[-1] == "Outline the club newsletter · due tomorrow"
    assert await todos.handle_chat(m, s, "club newsletter outline is urgent.")
    assert s.said[-1] == "Outline the club newsletter · due tomorrow · urgent"
    assert await todos.handle_chat(m, s, "what's on my list for club?")
    assert "• Outline the club newsletter · to do · yours · due tomorrow · urgent" in s.said[-1]
    assert await todos.handle_chat(m, s, "The club newsletter outline has no deadline")
    assert await todos.handle_chat(m, s, "club newsletter outline is not urgent")
    assert s.said[-1] == "Outline the club newsletter · normal priority"
    assert todos.get(m.store, eid)["item"] == {"run": "Outline the club newsletter"}


@pytest.mark.asyncio
async def test_what_names_no_entry_or_no_single_day_goes_on_as_an_ordinary_message(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    todos.add(m.store, "Outline the club newsletter", "club")
    s = Session()
    for text in ("the rent is due tomorrow", "this is urgent", "the club newsletter is due friday, can you draft it?",
                 "is the club newsletter due tomorrow?", "the club newsletter is due soon"):
        assert not await todos.handle_chat(m, s, text), text
    assert s.said == []
    group = Session(group=True)
    assert await todos.handle_chat(m, group, "the club newsletter is urgent")
    assert "newsletter" not in group.said[-1] and todos.view(m.store, "Club")[0]["priority"] == "normal"


def test_the_list_in_numbers(store):
    now = time.time()
    a = int(todos.add(store, "Book the hall", "club")["id"])
    b = int(todos.add(store, "Order the shirts", "club", path="bot")["id"])
    c = int(todos.add(store, "Collect the answers", "school")["id"])
    todos.set_meta(store, a, due_at=now - DAY)
    todos.set_meta(store, b, due_at=now + DAY)
    todos.check_off(store, c)
    with store._lock:
        store._db.execute("UPDATE todos SET created_at = ? WHERE id = ?", (now - 10 * DAY, a))
        store._db.commit()
    got = todos.stats(store)
    club = got["workstreams"]["Club"]
    assert (club["open"], club["overdue"], club["due_soon"], club["yours"], club["mine"], club["oldest_days"]) == (2, 1, 1, 1, 1, 10)
    assert club["opened_7d"] == 1 and got["workstreams"]["School"]["closed_by"] == {"owner": 1}
    assert (got["all"]["open"], got["all"]["opened_7d"], got["all"]["closed_7d"]) == (2, 2, 1)
    assert console_todos.stats(store)["all"]["open"] == 2


def test_the_console_sets_and_shows_it(store):
    eid = int(todos.add(store, "Book the hall", "club")["id"])
    out = console_todos.meta(store, {"id": eid, "priority": "high", "due_at": "2031-01-04"})
    assert out["ok"] and out["entry"]["priority"] == "high" and out["entry"]["deadline"]
    (shown,) = console_todos.workstream(store, "club")["entries"]
    assert (shown["priority"], shown["overdue"], shown["open_days"]) == ("high", False, 0)
    for bad in ({"id": eid, "priority": "asap"}, {"id": eid}, {"id": 999, "priority": "low"}):
        with pytest.raises(api.ValidationError):
            console_todos.meta(store, bad)

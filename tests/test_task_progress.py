"""Each ongoing task keeps a progress note, what is done and what is left; every run reads it first and writes it
last, and code keeps it when a run did not (gate/taskprogress.py, gate/tasktools.py). A real store; made-up names."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import settings, taskprogress, tasktools
from inkbox_claude.gate import task as taskmod
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.store import Store

from test_convrecord import owner_session
from test_sent_context import make_manager


@pytest.fixture
def m(tmp_path):
    store = Store(str(tmp_path / "gate.db"))
    yield SimpleNamespace(store=store, _is_owner_request=lambda r: r.chat_id == OWNER_THREAD)
    settings.bind(None)
    settings.invalidate()


def ask(m, text="send Dana the figures", *, owner=True, state="running", task=None):
    tid = task if task is not None else int(m.store.create_task(text, [])["id"])
    return m.store.create_request(chat_id=OWNER_THREAD if owner else "tg:555", sender="Robin", sender_name="Robin Vale",
                                  mode="telegram", subject="", original_message=text, summary=text, scopes=[],
                                  prompt=text, state=state, task_id=tid)


def update(m, req, **args):
    return asyncio.run(tasktools.run_update(args, m, req))


def note(m, req):
    return taskprogress.of(m.store.get_task(m.store.task_id_for_request(req.id)))


def test_done_adds_and_left_replaces(m):
    req = ask(m)
    tid = m.store.task_id_for_request(req.id)
    taskprogress.write(m.store, tid, done=["- Found the figures in the board folder"],
                       left=["Draft the email to Dana", "Send it once he says yes"], request=req.id)
    taskprogress.write(m.store, tid, done="Draft the email to Dana\nFound the figures in the board folder",
                       left=["Send it once he says yes"], request=req.id)
    got = taskprogress.of(m.store.get_task(tid))
    assert got["done"] == ["Found the figures in the board folder", "Draft the email to Dana"]
    assert got["left"] == ["Send it once he says yes"] and got["by"] == "run" and got["request"] == req.id
    taskprogress.write(m.store, tid, done=["Send it once he says yes"], request=req.id)     # left not given: kept,
    assert taskprogress.of(m.store.get_task(tid))["left"] == []                             # less what is now done
    taskprogress.write(m.store, tid, done=[f"step {i} " + "x" * 400 for i in range(30)], left=[], request=req.id)
    got = taskprogress.of(m.store.get_task(tid))
    assert len(got["done"]) == taskprogress.MAX_LINES and all(len(x) <= taskprogress.MAX_CHARS for x in got["done"])
    assert got["done"][-1].startswith("step 29")


def test_the_note_stays_on_the_task_through_a_state_change_and_other_metadata(m):
    req = ask(m)
    tid = m.store.task_id_for_request(req.id)
    taskprogress.write(m.store, tid, done=["Read the thread"], left=["Reply to Dana"], request=req.id)
    m.store.set_task_meta(tid, priority="high")
    m.store.set_task_state(tid, "done", by="owner", why="he said so")
    task = m.store.get_task(tid)
    assert taskprogress.of(task)["left"] == ["Reply to Dana"] and task.priority == "high"
    assert taskmod.PROGRESS not in taskmod.FIELDS                    # never set through the fields a person sets
    with pytest.raises(ValueError):
        m.store.set_task_meta(tid, progress={"done": []})


def test_a_run_keeps_the_note_of_its_own_task_without_naming_it(m):
    req = ask(m)
    said = update(m, req, done=["Found the figures"], left=["Send them to Dana"])
    assert "kept its progress note" in said
    assert note(m, req) == {**note(m, req), "done": ["Found the figures"], "left": ["Send them to Dana"], "by": "run"}
    assert "kept its progress note" in update(m, req, ref="this", left=[])
    assert note(m, req)["left"] == []
    other = ask(m, "book the room")
    update(m, req, ref=f"T{m.store.task_id_for_request(other.id)}", left=["Ask Lee which room"])
    assert note(m, other)["left"] == ["Ask Lee which room"]
    read = tasktools.run_read({"ref": f"T{m.store.task_id_for_request(other.id)}"}, m, req)
    assert "progress note" in read and "left: Ask Lee which room" in read


def test_only_his_own_request_keeps_a_note(m):
    theirs = ask(m, owner=False)
    assert "Only" in update(m, theirs, done=["x" * 20], left=[])
    assert note(m, theirs) == {}


def test_code_keeps_the_note_when_the_run_did_not(m):
    req = ask(m)
    tid = m.store.task_id_for_request(req.id)
    taskprogress.write(m.store, tid, left=["Send them to Dana"], request=0)
    taskprogress.after_run(m, req, "Send Dana the figures -> Found them in the board folder.", True)
    got = taskprogress.of(m.store.get_task(tid))
    assert got["by"] == "code" and got["request"] == req.id and got["unchecked"] is True
    assert got["done"] == [] and got["left"] == ["Send them to Dana"]        # only a run says what is done
    assert got["last"] == {"ok": True, "line": "Send Dana the figures -> Found them in the board folder."}
    read = taskprogress.lines_of(m.store.get_task(tid))
    assert any("not checked by the last run" in x for x in read) and "not kept by its last run" in read[0]
    assert any(x.strip().startswith("its last run ended: Send Dana the figures -> Found them") for x in read)


def test_a_run_that_kept_its_note_is_left_alone_and_a_failed_run_is_not_called_done(m):
    req = ask(m)
    tid = m.store.task_id_for_request(req.id)
    update(m, req, done=["Found the figures"], left=["Send them to Dana"])
    before = taskprogress.of(m.store.get_task(tid))
    taskprogress.after_run(m, req, "Send Dana the figures -> Found them.", True)
    assert taskprogress.of(m.store.get_task(tid)) == before
    again = ask(m, "try again", task=tid)
    taskprogress.after_run(m, again, "Send Dana the figures -> timed out after 300s", False)
    taskprogress.after_run(m, again, "Send Dana the figures -> timed out after 300s", False)
    got = taskprogress.of(m.store.get_task(tid))
    assert got["done"] == ["Found the figures"] and got["by"] == "code" and got["left"] == ["Send them to Dana"]
    assert got["last"] == {"ok": False, "line": "Send Dana the figures -> timed out after 300s"}
    assert any("its last run did not finish: " in x for x in taskprogress.lines_of(m.store.get_task(tid)))


def test_a_run_reads_its_tasks_note_and_an_index_of_the_others_first(m):
    req = ask(m)
    tid = m.store.task_id_for_request(req.id)
    other = ask(m, "book the room for Thursday")
    otid = m.store.task_id_for_request(other.id)
    closed = ask(m, "old thing")
    m.store.set_task_state(m.store.task_id_for_request(closed.id), "closed", by="owner", why="over")
    assert "No progress has been noted on it yet." in taskprogress.section(m.store, tid)
    taskprogress.write(m.store, tid, done=["Found the figures"], left=["Send them to Dana"], request=req.id)
    taskprogress.write(m.store, otid, left=["Ask Lee which room", "Send the invite"], request=other.id)
    text = taskprogress.section(m.store, tid)
    assert f"T{tid}" in text.splitlines()[0] and "done: Found the figures" in text and "left: Send them to Dana" in text
    line = next(x for x in text.splitlines() if x.startswith(f"T{otid} "))
    assert "book the room for Thursday" in line and "left: Ask Lee which room (+1)" in line
    assert "old thing" not in text and text.rstrip().endswith(taskprogress.EVERY_RUN)
    assert not any(x.startswith(f"T{tid} ·") for x in text.splitlines()[1:])      # itself is not in the index


def test_his_own_runs_prompt_carries_it_and_the_end_of_a_run_keeps_it(tmp_path, monkeypatch):
    monkeypatch.setenv("TODO_LOG", "1")
    mgr, _ = make_manager(tmp_path)
    s = owner_session(mgr)
    task = mgr.store.create_task("Send Dana the figures", [])
    taskprogress.write(mgr.store, task["id"], left=["Send them to Dana"], request=0)
    prompt = s.build_task_prompt("any news on the figures?", [], task)
    assert "PROGRESS NOTE" in prompt and "left: Send them to Dana" in prompt and taskprogress.EVERY_RUN in prompt
    req = mgr.store.create_request(chat_id=s.chat_id, sender="owner", sender_name="", mode="telegram", subject="",
                                   original_message="send dana the figures", summary="Send Dana the figures", scopes=[],
                                   prompt="p", state="approved", task_id=task["id"])
    mgr.task_note(req, "done", "Send Dana the figures -> Sent at 10:02.", state="done")
    got = taskprogress.of(mgr.store.get_task(task["id"]))
    assert got["by"] == "code" and got["last"] == {"ok": True, "line": "Send Dana the figures -> Sent at 10:02."}
    monkeypatch.setenv("TODO_LOG", "0")             # no to-do log, so no task_update: the run is not told to call it
    assert "PROGRESS NOTE" not in s.build_task_prompt("any news on the figures?", [], task)
    mgr.task_note(req, "request", "Waiting on him", state="open")           # not the end of a run: nothing kept
    assert taskprogress.of(mgr.store.get_task(task["id"])) == got


def test_the_run_is_told_to_keep_the_note_every_time():
    assert "every" in tasktools.UPDATE_DESCRIPTION and "PROGRESS NOTE" in tasktools.UPDATE_DESCRIPTION
    assert tasktools.UPDATE_SCHEMA["required"] == [] and {"done", "left"} <= set(tasktools.UPDATE_SCHEMA["properties"])

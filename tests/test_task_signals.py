"""What comes in updates the open work it bears on, whatever becomes of it as an item (gate/tasksignals.py).

The owner, 2026-12-29: "tasks should be updating their statuses as stuff comes in", "make sure signals update those even
if no suggested task comes out of signals." An item the routing ignored, or the decision kept as nothing, told the open
work it was about nothing.

A throwaway store, made-up people and example.com addresses only; no mailbox is read and nothing is sent anywhere."""
from __future__ import annotations

import ast
import asyncio
import json
import pathlib

from inkbox_claude.gate import outside, taskprogress, tasksignals, todos
from tests.test_outside import DANA, LATER, SERVER, card, world  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parents[1]
# Dana writes again in the same conversation (a mail conversation is named by its first message).
AGAIN = {"key": f"{SERVER}:m-dana-2", "thread_id": "m-dana", "title": "Re: Sample proposals", "detail": DANA,
         "when": LATER, "gist": "No need to reply after all, Lee already sent me what I needed."}
OTHER = {"key": f"{SERVER}:m-lee", "thread_id": "m-lee", "title": "Lunch", "detail": "Lee Park <lee@example.com>",
         "when": LATER, "gist": "Got the list, thank you."}


def verdicts(*things):
    asked = []

    async def model(system, prompt):
        asked.append(json.loads(prompt))
        return json.dumps({"things": [{"id": chr(ord("A") + i), **t} for i, t in enumerate(things)]})
    model.asked = asked
    return model


def read(m, item, model, source="mail"):
    return asyncio.run(tasksignals.read_items(m, source, [dict(item)], model=model))


def own_task(m, title, people):
    """A task of his own, whose words were understood to be about these people."""
    tid = m.store.create_task(title, [])["id"]
    req = m.store.create_request(chat_id="owner", sender="owner", sender_name="", mode="telegram", subject="",
                                 original_message=title, summary=title, scopes=[], prompt=title, state="done",
                                 task_id=tid)
    m.store.put_status(req.id, "understood", {"people": [{"name": p} for p in people]})
    return tid


# ---------------------------------------------------------------------------------------------
# tied by its conversation: an open item
# ---------------------------------------------------------------------------------------------

def test_what_comes_in_on_the_same_conversation_closes_the_open_item_it_finishes(world):
    rid = card(world)
    entry = next(e for e in todos.entries(world.store) if e["request_id"] == rid)
    model = verdicts({"bears": True, "finishes": True, "line": "She no longer needs a reply.", "done": [], "left": []})
    rows = read(world, AGAIN, model)
    assert [(r["tied"], r["outcome"]) for r in rows] == [("conversation", "settled")]
    req = world.store.get_request(rid)
    assert req.state == "done" and req.status["outside"][-1]["act"] == "arrived"
    assert todos.get(world.store, entry["id"])["closed_by"] == "signal"
    # Quietly: the card is edited where it stands with who wrote what, and nothing new goes to him.
    world.card_outcome.assert_awaited_once()
    line = world.card_outcome.await_args.args[1]
    assert line.startswith("Dana Lee (") and line.endswith("She no longer needs a reply.")
    world.send_to_approver.assert_not_called()
    asked = model.asked[0]
    assert "No need to reply after all" in asked["what came in"]["says"] and len(asked["his open things"]) == 1
    assert asked["his open things"][0]["tied by"] == "it is about this same conversation"


def test_what_changes_it_without_finishing_it_is_one_line_on_its_record_and_it_stays_open(world):
    rid = card(world)
    model = verdicts({"bears": True, "finishes": False, "line": "She also wants the price list.", "done": [],
                      "left": ["send the price list too"]})
    assert [r["outcome"] for r in read(world, AGAIN, model)] == ["noted"]
    req = world.store.get_request(rid)
    note = req.status["outside"][-1]
    assert req.state == "pending" and note["outcome"] == "part" and note["left"] == "send the price list too"
    assert "She also wants the price list." in note["line"]
    world.card_outcome.assert_not_awaited()
    # Read once: the same item is never read against that open item again.
    again = verdicts({"bears": True, "finishes": True, "line": "x"})
    assert read(world, AGAIN, again) == [] and again.asked == []


def test_an_item_about_more_than_one_thing_is_noted_never_closed(world, monkeypatch):
    rid = card(world)
    real = outside.units
    monkeypatch.setattr(outside, "units",
                        lambda store: [{**u, "more": "its work is more than the reply"} for u in real(store)])
    rows = read(world, AGAIN, verdicts({"bears": True, "finishes": True, "line": "That is all she needed."}))
    assert [r["outcome"] for r in rows] == ["noted"] and world.store.get_request(rid).state == "pending"


def test_no_change_when_it_is_about_something_else_or_could_not_be_judged(world):
    rid = card(world)
    assert read(world, AGAIN, verdicts({"bears": False, "finishes": True, "line": "x"})) == []

    async def broken(system, prompt):
        raise RuntimeError("no model")

    async def shapeless(system, prompt):
        return "I think it is done."
    assert read(world, AGAIN, broken) == [] and read(world, AGAIN, shapeless) == []
    assert world.store.get_request(rid).state == "pending" and not world.store.get_request(rid).status.get("outside")
    # A finish that names something still owed is not a finish.
    rows = read(world, AGAIN, verdicts({"bears": True, "finishes": True, "line": "Almost.", "left": ["one more file"]}))
    assert [r["outcome"] for r in rows] == ["noted"] and world.store.get_request(rid).state == "pending"


def test_nothing_tied_asks_no_model_and_the_switch_turns_it_off(world, monkeypatch):
    card(world)
    model = verdicts({"bears": True, "finishes": True, "line": "x"})
    assert read(world, OTHER, model) == [] and model.asked == []
    monkeypatch.setenv("GATE_TASK_SIGNALS", "0")
    assert read(world, AGAIN, model) == [] and model.asked == []


# ---------------------------------------------------------------------------------------------
# tied by the person: a task of his own
# ---------------------------------------------------------------------------------------------

def test_a_task_about_the_person_takes_what_is_done_and_left_and_is_never_closed_by_it(world):
    tid = own_task(world, "Send Lee the trader list", ["Lee Park"])
    model = verdicts({"bears": True, "finishes": True, "line": "He has the list now.", "done": ["Lee has the list"],
                      "left": []})
    rows = read(world, OTHER, model)
    assert rows == [{"item": f"mail:{OTHER['key']}", "on": f"T{tid}", "tied": "person", "outcome": "noted"}]
    task = world.store.get_task(tid)
    note = taskprogress.of(task)
    assert note["by"] == "signal" and note["done"] == ["Lee has the list"] and note["left"] == []
    assert task.is_open                                   # the same person writes about more than one thing
    events = world.store.task_with_events(tid, limit=5)["events"]
    assert any(e["kind"] == "note" and "He has the list now." in e["text"] for e in events)
    assert "kept from what came in" in "\n".join(taskprogress.lines_of(task))
    assert model.asked[0]["his open things"][0]["tied by"] == "it is about this same person"


def test_a_task_about_someone_else_is_not_tied(world):
    own_task(world, "Send Dana the trader list", ["Dana Whitfield"])
    model = verdicts({"bears": True, "finishes": True, "line": "x"})
    assert read(world, OTHER, model) == [] and model.asked == []


# ---------------------------------------------------------------------------------------------
# the ties themselves, and where the step starts
# ---------------------------------------------------------------------------------------------

def test_the_same_conversation_is_an_exact_identifier_never_a_likeness():
    mail = {"kind": "mail", "server": "s", "message_id": "m-1", "thread_id": "", "also": []}
    same = tasksignals.same_conversation
    assert same(mail, {"kind": "mail", "server": "s", "thread_id": "m-1", "message_id": "m-2"})
    assert not same(mail, {"kind": "mail", "server": "s", "thread_id": "m-9", "message_id": "m-2"})
    assert not same(mail, {"kind": "mail", "server": "other", "thread_id": "m-1", "message_id": "m-2"})
    assert not same(mail, {"kind": "mail", "server": "s", "thread_id": "", "message_id": "m-1"})
    chat = {"kind": "chat", "app": "telegram", "chat": "4242"}
    assert same(chat, {"kind": "chat", "app": "telegram", "chat": 4242})
    assert not same(chat, {"kind": "chat", "app": "imessage", "chat": "4242"})
    assert not same(chat, mail) and not same(None, mail) and not same(mail, None)


def test_one_person_by_name():
    same = tasksignals.same_person
    assert same("Dana Lee <dana@example.com>", "Dana Lee") and same("Dana", "Dana Lee")
    assert same("dana lee", "Dana M. Lee")
    assert not same("Dana Lee", "Dana Whitfield") and not same("Lee Park", "Dana Lee") and not same("", "Dana Lee")


def test_every_claimed_item_is_handed_over_before_any_is_ignored():
    # An item the routing ignores never reaches the decision; it has still said something about what is open.
    tree = ast.parse((ROOT / "inkbox_claude/gate/arrive.py").read_text())
    handle = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "handle")
    calls = [(c.lineno, ast.unparse(c.func)) for c in ast.walk(handle) if isinstance(c, ast.Call)]
    started = min(line for line, f in calls if f == "tasksignals.start")
    routed = min(line for line, f in calls if f == "routes")
    assert started < routed


def test_the_suite_never_starts_it_by_itself(world):
    assert tasksignals.IN_TESTS is False
    tasksignals.start(world, "mail", [dict(AGAIN)])
    assert not tasksignals._running

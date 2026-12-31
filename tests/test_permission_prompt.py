"""Yes and No under the text about a permission prompt on the owner's machine (gate/permprompt.py).

A wrong answer here would let a command run that he did not allow, so most of these are about what a tap does NOT do.
The real store, the real send path and the real settle; only Telegram itself is a stand-in."""
from __future__ import annotations

import asyncio
import json

import pytest

from inkbox_claude.gate import localproof, ownerroute, permprompt
from tests.test_stale_buttons import Telegram, owner_manager, put, stored, tap

PID, OTHER = "a" * 32, "b" * 32
ASK = {"op": "ask", "id": PID, "session": "Garden plans", "tool": "Bash", "what": "Print one word",
       "command": "echo pineapple"}


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def env(tmp_path, monkeypatch):
    permprompt._seen.clear()
    monkeypatch.setattr(ownerroute, "telegram_ready", lambda manager: True)
    m, _ = owner_manager(tmp_path)
    m.tg = Telegram(monkeypatch)
    m.texts = []

    async def send(text, **kw):
        m.texts.append((text, kw))
        put(m, text, {"telegram_buttons": kw["buttons"]}, mid=str(16 + len(m.texts)))
    m.send_to_approver = send
    return m


def ask(m, **over):
    return run(permprompt.handle(m, {**ASK, **over}))


def poll(m, pid=PID):
    return run(permprompt.handle(m, {"op": "poll", "id": pid})).get("state")


def press(m, letter="y", pid=PID, mid="17", **over):
    return run(permprompt.tap(m, {**tap(f"perm:{pid}:{letter}", mid=mid), **over}))


def test_the_text_names_the_session_and_the_command_and_carries_yes_and_no(env):
    assert ask(env)["ok"]
    text, kw = env.texts[0]
    assert text == ("Garden plans is waiting for your yes in the terminal.\nBash: Print one word\n"
                    "Command: echo pineapple")
    assert [[b["text"] for b in r] for r in kw["buttons"]] == [["Yes", "No"]]
    assert kw["exact"] and kw["channel"] == "telegram"
    assert poll(env) == "open"


def test_a_prompt_held_for_his_tap_does_not_send_him_to_the_terminal(env):
    """2026-12-29: a subagent's prompt is not on screen while the machine waits for his tap, so its text is the
    prompt: it carries Yes and No and never says the terminal has it or the whole command."""
    long = "echo " + "pineapple " * 80
    assert ask(env, agent=True, held=True, command=long)["ok"]
    text, kw = env.texts[0]
    assert text.split("\n")[0] == "Garden plans is waiting for your yes (asked by one of its agents)."
    assert "terminal" not in text and [[b["text"] for b in r] for r in kw["buttons"]] == [["Yes", "No"]]
    assert press(env, "y") == {"result": "yes"} and poll(env) == "yes"
    assert telegram_words(env.tg.edits[-1].text).startswith("Answered Yes: Garden plans (asked by one of its agents).")
    # Only the machine's own true marks it: anything else is a prompt that is on screen.
    for i, value in enumerate(("yes", 1, None)):
        pid = f"{i + 1}" * 32
        ask(env, id=pid, agent=True, held=value)
        assert env.texts[-1][0].startswith("Garden plans is waiting for your yes in the terminal (asked by one of its")


@pytest.mark.parametrize("letter,state,word", [("y", "yes", "Yes"), ("n", "no", "No")])
def test_his_tap_is_the_answer_and_the_message_says_so(env, letter, state, word):
    ask(env)
    assert press(env, letter) == {"result": state}
    assert poll(env) == state
    edit = env.tg.edits[-1]
    assert telegram_words(edit.text).startswith(f"Answered {word}: Garden plans.") and "echo pineapple" in edit.text
    assert edit.buttons == [] and stored(env)["telegram_buttons"] == []


def test_a_second_tap_changes_nothing(env):
    ask(env)
    press(env, "n")
    assert press(env, "y")["result"] == "already"
    assert poll(env) == "no" and env.tg.said[-1] == "Already answered."


@pytest.mark.parametrize("who", [{"from_id": "7"}, {"is_bot": True}, {"chat_type": "group"}, {"chat_id": "-100"},
                                 {"from_id": ""}])
def test_only_the_owner_in_his_own_chat(env, who):
    ask(env)
    assert press(env, **who)["result"] == "refused"
    assert poll(env) == "open"


def test_a_tap_answers_only_its_own_prompt(env):
    ask(env)
    ask(env, id=OTHER, what="Remove a folder", command="rm -r x")
    press(env, "y")
    assert (poll(env), poll(env, OTHER)) == ("yes", "open")


@pytest.mark.parametrize("data", ["perm:" + "c" * 32 + ":y", "perm::y", f"perm:{PID}:yes", f"perm:{PID}:y ",
                                  f"perm:{PID}", f"xperm:{PID}:y"])
def test_an_unknown_button_changes_nothing(env, data):
    ask(env)
    assert run(permprompt.tap(env, tap(data)))["result"] == "unknown"
    assert poll(env) == "open"


def test_a_tap_with_nobody_there_to_act_on_it_is_not_kept(env):
    ask(env)
    permprompt._seen[PID] -= permprompt.ALIVE_S + 1
    assert press(env)["result"] == "unreachable"
    assert poll(env) == "open", "a yes given now is never applied at some later time"
    assert env.tg.edits == []
    assert press(env)["result"] == "yes", "its hook polls again: the buttons work again"


def test_after_a_restart_the_prompt_is_still_answerable_once_its_hook_polls(env):
    ask(env)
    permprompt._seen.clear()
    assert press(env)["result"] == "unreachable"
    poll(env)
    assert press(env)["result"] == "yes"


@pytest.mark.parametrize("how,head", [("terminal", "Answered in the terminal: Garden plans."),
                                      ("gone", "No longer waiting: Garden plans.")])
def test_answered_there_first_the_buttons_die(env, how, head):
    ask(env)
    run(permprompt.handle(env, {"op": "close", "id": PID, "how": how}))
    assert telegram_words(env.tg.edits[-1].text).startswith(head) and env.tg.edits[-1].buttons == []
    assert press(env)["result"] == "already"
    assert poll(env) == how


def test_a_tap_that_came_too_late_is_put_right(env):
    ask(env)
    press(env)
    run(permprompt.handle(env, {"op": "close", "id": PID, "how": "terminal"}))
    assert telegram_words(env.tg.edits[-1].text).startswith("Answered in the terminal: Garden plans.")
    assert poll(env) == "terminal"


def test_answered_there_while_the_text_was_on_its_way(env):
    sent = env.send_to_approver

    async def slow(text, **kw):
        await permprompt.handle(env, {"op": "close", "id": PID, "how": "terminal"})
        await sent(text, **kw)
    env.send_to_approver = slow
    assert ask(env)["state"] == "terminal"
    assert env.tg.edits[-1].buttons == []


def test_asked_again_after_a_lost_answer_is_one_text(env):
    ask(env)
    ask(env)
    assert len(env.texts) == 1


def test_a_long_or_masked_command_says_where_the_whole_one_is(env):
    ask(env, command="echo " + "x" * 900)
    assert env.texts[-1][0].endswith(permprompt.WHOLE) and len(env.texts[-1][0]) < 700
    ask(env, id=OTHER, command="curl -H 'Authorization: Bearer sk-ant-" + "a1B2" * 12 + "' https://example.test")
    assert "a1B2a1B2" not in env.texts[-1][0] and env.texts[-1][0].endswith(permprompt.WHOLE)


def test_no_character_can_make_a_command_read_as_another(env):
    ask(env, command="echo safe\u202e fdsa\u200b \ue000x\ue001")
    text = env.texts[-1][0]
    assert not any(c in text for c in "\u202e\u200b\ue000\ue001") and text.endswith(permprompt.WHOLE)


@pytest.mark.parametrize("bad", [{"id": "short"}, {"id": PID.upper()}, {"op": "yes"}, {"op": "approve"},
                                 {"what": "", "command": ""}])
def test_what_the_machine_may_not_ask(env, bad):
    if "op" in bad:
        ask(env)
    with pytest.raises(permprompt.Refused):
        ask(env, **bad)


def test_the_machine_cannot_answer_for_him(env):
    ask(env)
    with pytest.raises(permprompt.Refused):
        run(permprompt.handle(env, {"op": "close", "id": PID, "how": "yes"}))
    assert poll(env) == "open"


def test_the_route_is_only_on_the_local_socket(env, tmp_path):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    path = "/tmp/perm-test-%s.sock" % abs(hash(str(tmp_path)))

    async def go():
        async with TestClient(TestServer(localproof.app(env, path))) as over_tcp:
            assert (await over_tcp.post("/permission", json=ASK)).status == 404
        runner = web.AppRunner(localproof.app(env, path))
        await runner.setup()
        await web.UnixSite(runner, path).start()
        loop = asyncio.get_running_loop()
        try:
            asked = await loop.run_in_executor(None, localproof._post, "/permission", ASK, path, 10)
            polled = await loop.run_in_executor(None, localproof._post, "/permission", {"op": "poll", "id": PID}, path, 10)
            refused = await loop.run_in_executor(None, localproof._post, "/permission", {"op": "poll"}, path, 10)
        finally:
            await runner.cleanup()
        return asked, polled, refused
    asked, polled, refused = run(go())
    assert asked["ok"] and polled["state"] == "open" and refused["ok"] is False
    assert len(env.texts) == 1


class Sent:
    """What the real send path hands to Telegram for the first text, with a delivery that succeeds."""

    def __init__(self, tmp_path, monkeypatch, change=None):
        permprompt._seen.clear()
        monkeypatch.setattr(ownerroute, "telegram_ready", lambda manager: True)
        self.m, _ = owner_manager(tmp_path)
        self.tg, self.out = Telegram(monkeypatch), []
        real = self.m._send

        async def send(target, text, mode, meta, **kw):
            return await real(target, change(text) if change else text, mode, meta, **kw)
        self.m._send = send

        async def deliver(target, text, mode, meta):
            self.out.append((text, meta))
            meta["_sent_message_id"] = "77"
        self.m.send_fn = deliver

    def row(self):
        rows = self.m.store._db.execute("SELECT * FROM outbox ORDER BY id DESC LIMIT 1").fetchall()
        return dict(rows[0])


def deliver_all(s, monkeypatch):
    """The stand-in delivery gives no Telegram id, so the row gets one as the send returns."""
    real = s.m.send_to_approver

    async def then_id(text, **kw):
        await real(text, **kw)
        s.m.store.set_outbox_state(s.row()["id"], "sent", provider_message_id="tg:42:77")
    s.m.send_to_approver = then_id


@pytest.mark.parametrize("command", ["echo *a* _b_ `c` <i>d</i>", "python3 -c 'print({\"tool\": 1})'",
                                     "git push --force origin main", "mcp__crm__delete_person"])
def test_the_real_send_shows_exactly_what_would_run(tmp_path, monkeypatch, command):
    s = Sent(tmp_path, monkeypatch)
    deliver_all(s, monkeypatch)
    assert run(permprompt.handle(s.m, {**ASK, "command": command}))["ok"]
    want = f"Garden plans is waiting for your yes in the terminal.\nBash: Print one word\nCommand: {command}"
    shown = s.tg.edits[-1].text if s.tg.edits else s.row()["text"]
    assert telegram_words(shown) == want
    assert [b["text"] for r in json.loads(s.row()["meta_json"])["telegram_buttons"] for b in r] == ["Yes", "No"]
    assert not s.tg.edits or [b["text"] for r in s.tg.edits[-1].buttons for b in r] == ["Yes", "No"]


def telegram_words(text):
    from inkbox_claude import telegram
    return "".join(c for c in text if c not in telegram.BOLD)


def test_a_word_changed_on_its_way_out_is_put_back(tmp_path, monkeypatch):
    s = Sent(tmp_path, monkeypatch, change=lambda t: t.replace("pineapple", "apple"))
    deliver_all(s, monkeypatch)
    run(permprompt.handle(s.m, ASK))
    assert telegram_words(s.tg.edits[-1].text).endswith("Command: echo pineapple")
    assert [b["text"] for r in s.tg.edits[-1].buttons for b in r] == ["Yes", "No"]


def test_with_no_telegram_chat_nothing_is_sent(env, monkeypatch):
    monkeypatch.setattr(ownerroute, "telegram_ready", lambda manager: False)
    with pytest.raises(permprompt.Refused):
        ask(env)
    assert env.texts == [] and permprompt.get(env.store, PID) is None


def test_a_text_that_never_left_is_said_so(env):
    async def lost(text, **kw):
        return None
    env.send_to_approver = lost
    assert ask(env)["ok"] is False
    assert poll(env) == "gone"


def test_the_sentence_that_something_waits_is_true_only_while_it_does(env):
    meta = {"telegram_buttons": permprompt.buttons(PID)}
    assert not permprompt.is_open_card(env.store, meta)
    ask(env)
    assert permprompt.is_open_card(env.store, meta) and not permprompt.is_open_card(env.store, {})
    press(env)
    assert not permprompt.is_open_card(env.store, meta)


# -- a question with choices ---------------------------------------------------------------------------

QUESTION = {"op": "ask", "id": PID, "session": "Garden plans", "question": "Which color should the shed be?",
            "options": [{"label": "Green", "description": "matches the hedge"},
                        {"label": "Blue", "description": "matches the door"}], "multi": False}


def quiz(m, **over):
    return run(permprompt.handle(m, {**QUESTION, **over}))


def polled(m, pid=PID):
    return run(permprompt.handle(m, {"op": "poll", "id": pid}))


def answer(m, text, mid="17", **over):
    u = {"chat_id": "42", "from_id": "42", "is_bot": False, "is_group": False, "media": [], "text": text,
         "reply_to": {"message_id": mid}, **over}
    return run(permprompt.reply(m, u))


def test_a_question_has_a_bold_header_a_line_a_choice_and_a_button_each(env):
    from inkbox_claude.telegram import BOLD
    assert quiz(env)["ok"]
    text, kw = env.texts[0]
    assert text == ("Garden plans asks: Which color should the shed be?\nGreen: matches the hedge\n"
                    "Blue: matches the door\nOther: your reply to this message")
    assert [[b["text"] for b in r] for r in kw["buttons"]] == [["Green"], ["Blue"]]
    shown = env.tg.edits[-1]
    assert shown.text.startswith(f"{BOLD[0]}Garden plans asks: Which color should the shed be?{BOLD[1]}\n")
    assert f"{BOLD[0]}Green{BOLD[1]}: matches the hedge" in shown.text and len(shown.buttons) == 2
    assert polled(env) == {"ok": True, "state": "open"}


def test_a_tap_is_the_answer_to_a_question(env):
    quiz(env)
    assert press(env, "1") == {"result": "answered"}
    assert polled(env) == {"ok": True, "state": "answered", "picked": [1], "text": ""}
    edit = env.tg.edits[-1]
    assert telegram_words(edit.text) == ("Answered: Garden plans: Which color should the shed be?\nAnswer: Blue")
    assert edit.buttons == [] and stored(env)["telegram_buttons"] == []
    assert press(env, "0")["result"] == "already" and polled(env)["picked"] == [1]


def test_several_choices_are_picked_and_then_done(env):
    quiz(env, multi=True)
    assert [b["text"] for r in env.texts[0][1]["buttons"] for b in r] == ["Green", "Blue", "Done"]
    assert press(env, "d")["result"] == "nothing"
    assert press(env, "1")["result"] == "picked" and press(env, "0")["result"] == "picked"
    assert telegram_words(env.tg.edits[-1].text).endswith("Picked: Green, Blue")
    assert len(env.tg.edits[-1].buttons) == 3 and polled(env)["state"] == "open"
    press(env, "1")
    assert press(env, "d") == {"result": "answered"}
    assert polled(env)["picked"] == [0] and env.tg.edits[-1].buttons == []


def test_his_reply_to_the_message_is_an_answer_in_his_own_words(env):
    quiz(env)
    assert answer(env, "Red, like the gate") is True
    assert polled(env) == {"ok": True, "state": "answered", "picked": [], "text": "Red, like the gate"}
    assert telegram_words(env.tg.edits[-1].text).endswith("Answer: Red, like the gate")
    assert env.tg.edits[-1].buttons == []
    assert answer(env, "Yellow") is False, "answered: a later reply is an ordinary message"


@pytest.mark.parametrize("over", [{"from_id": "7"}, {"is_bot": True}, {"is_group": True}, {"chat_id": "-100"},
                                  {"media": [{"kind": "photo"}]}, {"text": ""}, {"text": "/stop"},
                                  {"reply_to": {"message_id": "999"}}, {"reply_to": None}])
def test_what_is_not_an_answer_stays_an_ordinary_message(env, over):
    quiz(env)
    assert answer(env, over.pop("text", "Red"), **over) is False
    assert polled(env)["state"] == "open"


def test_a_reply_to_a_yes_or_no_prompt_is_an_ordinary_message(env):
    ask(env)
    assert answer(env, "yes") is False and poll(env) == "open"


def test_a_reply_with_nobody_there_answers_nothing_and_says_so(env):
    quiz(env)
    permprompt._seen[PID] -= permprompt.ALIVE_S + 1
    said = []

    async def send(text, **kw):
        said.append(text)
    env.send_to_approver = send
    assert answer(env, "Red") is True and said == [permprompt.UNREACHABLE]
    assert permprompt.get(env.store, PID)["state"] == "open"


@pytest.mark.parametrize("letter", ["y", "n", "2", "7", "d"])
def test_a_button_a_question_does_not_have_changes_nothing(env, letter):
    quiz(env)
    assert press(env, letter)["result"] == "unknown"
    assert polled(env)["state"] == "open"


def test_a_number_does_not_answer_a_yes_or_no_prompt(env):
    ask(env)
    assert press(env, "0")["result"] == "unknown" and poll(env) == "open"


@pytest.mark.parametrize("how,head", [("terminal", "Answered in the terminal: Garden plans: Which color"),
                                      ("gone", "No longer waiting: Garden plans: Which color")])
def test_a_question_answered_there_loses_its_buttons(env, how, head):
    quiz(env)
    run(permprompt.handle(env, {"op": "close", "id": PID, "how": how}))
    edit = env.tg.edits[-1]
    assert telegram_words(edit.text).startswith(head) and edit.buttons == []
    assert press(env, "0")["result"] == "already" and answer(env, "Red") is False


@pytest.mark.parametrize("bad", [{"question": ""}, {"options": []}, {"options": "Green"}, {"options": [{}]},
                                 {"options": [{"label": "x"}] * 9}])
def test_a_question_that_cannot_be_shown_is_refused(env, bad):
    with pytest.raises(permprompt.Refused):
        quiz(env, **bad)
    assert env.texts == []


def test_the_real_send_shows_a_question_with_its_buttons(tmp_path, monkeypatch):
    from inkbox_claude.telegram import BOLD
    s = Sent(tmp_path, monkeypatch)
    deliver_all(s, monkeypatch)
    assert run(permprompt.handle(s.m, {**QUESTION, "question": "Should the *shed* be green?"}))["ok"]
    shown = s.tg.edits[-1].text
    assert shown.startswith(f"{BOLD[0]}Garden plans asks: Should the *shed* be green?{BOLD[1]}\n")
    assert [b["text"] for r in s.tg.edits[-1].buttons for b in r] == ["Green", "Blue"]
    assert [b["text"] for r in json.loads(s.row()["meta_json"])["telegram_buttons"] for b in r] == ["Green", "Blue"]

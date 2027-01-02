"""A run's yes-or-no question reaches the owner as that question with its own answers, and a run of his own
request does the work his message asks for instead of asking whether to.

The rules (2026-12-15):
- A card for an ask of kind "permission" shows the ask's question as its words and the ask's own options as
  its buttons, on Telegram, on iMessage and in the console's copy of the card. No ask of any kind reaches him
  as a bare headline over generic buttons.
- His own message asking for work is his yes to that work: the run does it (for code, a change opened for
  review; only the merge waits for his yes). Asking stays right when something is truly undecided, when a
  step goes out to others or cannot be undone (a send, a merge, a delete, a payment), or when a tool's answer
  says the step needs his yes.

Invented people, chats and repos only; no model is called."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import askcard, askwords, codework, executor, outcomes, permhook, replystyle, workactions
from tests import cardcases
from test_prepare import manager  # noqa: F401

QUESTION = "Shall I add the finer filters to the shop's Orders page as a backend and frontend change?"
OWN_OPTIONS = ["Yes, the shop", "Not now"]
GENERIC = {"Run", "Allow", "Edit", "Skip", "Always allow", "Go", "Answer", "Send", "Book", "Update", "Delete",
           "Merge", "Build", "Submit", "Share", "Save draft", "Draft", "More", "Start", "Create"}


# ---------------------------------------------------------------------------------------------
# the card
# ---------------------------------------------------------------------------------------------

def test_a_stored_permission_ask_is_its_question_with_its_own_answers(tmp_path, monkeypatch):
    got = cardcases.permission_question(tmp_path, monkeypatch)
    assert got["telegram"] == "Your answer is needed\n\nQuestion: " + QUESTION
    assert got["buttons"] == OWN_OPTIONS
    assert "Is this done" not in got["telegram"]           # never the request's name in place of the question
    view = got["console"]
    assert view["kind"] == "question" and view["question"] == QUESTION
    assert view["answers"] == OWN_OPTIONS
    assert [b["label"] for b in view["buttons"]] == OWN_OPTIONS
    assert QUESTION in got["imessage"]


def test_its_answer_buttons_answer_the_run_with_that_answer(tmp_path, monkeypatch):
    got = cardcases.permission_question(tmp_path, monkeypatch)
    m, req = got["manager"], got["req"]
    m._cards_settled = {req.id: 9e12}          # nothing to edit on Telegram in a test
    resumed = []

    async def execute(r, **k):
        resumed.append(dict((r.status or {}).get("deferred_decision") or {}))
    m.execute = execute
    out = asyncio.run(askcard.console_decide(m, req.id, "answer", answer=0))
    assert out["ok"], out
    assert out["line"] == OWN_OPTIONS[0]
    assert resumed and resumed[0].get("answer") == OWN_OPTIONS[0] and resumed[0].get("allow") is True


def test_a_permission_ask_without_answers_is_answered_yes_or_no(tmp_path, monkeypatch):
    got = cardcases.permission_question_bare(tmp_path, monkeypatch)
    assert got["telegram"] == "Your answer is needed\n\nQuestion: " + QUESTION
    assert got["buttons"] == ["Yes", "No"]
    assert got["console"]["answers"] == ["Yes", "No"]


def test_a_permission_ask_on_someone_elses_request_still_shows_the_question(tmp_path, monkeypatch):
    got = cardcases.permission_question_for_someone(tmp_path, monkeypatch)
    assert QUESTION in got["telegram"]
    assert got["buttons"][:2] == OWN_OPTIONS


def test_the_read_only_render_shows_the_question_and_its_answers(tmp_path, monkeypatch):
    got = cardcases.permission_question(tmp_path, monkeypatch)
    out = asyncio.run(askcard.dry_render(got["manager"], got["req"].id))
    assert out["telegram"] == "Your answer is needed\n\nQuestion: " + QUESTION
    assert [b["text"] for row in out["buttons"] for b in row] == OWN_OPTIONS
    assert QUESTION in out["imessage"]


@pytest.mark.parametrize("kind", list(cardcases.KINDS))
def test_no_ask_kind_reaches_him_as_a_bare_headline(kind, tmp_path, monkeypatch):
    got = cardcases.KINDS[kind](tmp_path, monkeypatch)
    lines = [ln for ln in got["telegram"].split("\n") if ln.strip()]
    own_answers = [b for b in got["buttons"] if b not in GENERIC]
    # Whatever the ask holds to say is on the card: its question as words, its own answers as buttons.
    ask = (got["req"].status or {}).get("ask") or {}
    if ask.get("question"):
        assert " ".join(ask["question"].split()) in " ".join(got["telegram"].split()), got["telegram"]
    for option in ask.get("options") or []:
        assert replystyle.choice_label(option) in got["buttons"], (option, got["buttons"])
    if got["console"]["takes_words"]:
        # A question: the question is the card's words and its answers (when it has any) are its buttons.
        assert got["console"]["question"] and got["console"]["question"] in got["telegram"].replace("\n", " ")
        if got["console"]["answers"]:
            assert own_answers, got["buttons"]
    else:
        # Anything else: never the headline alone over generic buttons.
        assert len(lines) >= 2, got["telegram"]


def test_a_question_first_line_is_never_swapped_out_for_a_headline():
    req = SimpleNamespace(id=7, state="pending", summary="Is this done", status={}, original_message="")
    shown, *_ = askcard.render_card("Is the new filter set right for the shop?", 7, "telegram", req=req)
    from inkbox_claude import telegram
    assert "Is the new filter set right for the shop?" in telegram.visible(shown)


# ---------------------------------------------------------------------------------------------
# the ask itself
# ---------------------------------------------------------------------------------------------

def _ask(req, question, kind="permission", options=None, from_owner=True):
    args = {"question": question, "kind": kind}
    if options:
        args["options"] = options
    return permhook.decide(req, outcomes.ASK_TOOL, args, {outcomes.ASK_TOOL}, from_owner=from_owner, protected=[],
                           manager=None, confirm_sends=False, owner_handle=None)


@pytest.fixture
def asking(monkeypatch):
    monkeypatch.setattr(outcomes, "ask_enabled", lambda: True)
    askwords._OWN_WORK_REFUSED.clear()
    askwords._FRAGMENT_REFUSED.clear()


def test_his_plain_please_add_x_never_becomes_a_permission_ask_for_x(asking):
    req = SimpleNamespace(id=5101, status={}, schedule_id=None)
    decision, reason, kind = _ask(req, QUESTION, options=OWN_OPTIONS)
    assert decision == "deny" and kind == "ask"
    assert "do it now" in reason and "change_code" in reason
    decision, *_ = _ask(req, "<b>Orders page.</b> Want me to start on the finer filters?")
    assert decision == "defer"       # a second ask from the same run still reaches him


def test_when_his_message_asks_to_be_checked_with_first_the_question_goes(asking):
    for message in ("add finer filters to the orders page, but ask me before you start",
                    "add finer filters to the orders page and wait for my ok"):
        req = SimpleNamespace(id=5105, status={}, schedule_id=None, original_message=message)
        assert _ask(req, QUESTION, options=OWN_OPTIONS)[0] == "defer", message


def test_someone_elses_request_may_still_ask_him_whether_to_do_it(asking):
    req = SimpleNamespace(id=5102, status={}, schedule_id=None)
    assert _ask(req, QUESTION, from_owner=False)[0] == "defer"


@pytest.mark.parametrize("question", [
    "Shall I merge the pull request for the cart total fix?",
    "Should I send the trail map to Sam Rivera now?",
    "Should I delete the old order rows from the shop's database?",
    "Shall I pay the venue deposit with the club card?",
])
def test_a_merge_a_send_a_delete_and_a_payment_still_ask(question, asking):
    req = SimpleNamespace(id=5103, status={}, schedule_id=None)
    assert _ask(req, question)[0] == "defer", question


def test_a_merge_still_comes_as_its_own_card(tmp_path, monkeypatch):
    got = cardcases.merge(tmp_path, monkeypatch)
    assert got["buttons"][:2] == ["Merge", "Edit"]


def test_a_truly_ambiguous_request_still_asks_its_question(asking, tmp_path, monkeypatch):
    req = SimpleNamespace(id=5104, status={}, schedule_id=None)
    q = "Which page should get the finer filters, the shop's Orders page or the admin app's Orders page?"
    assert _ask(req, q, kind="input", options=["The shop", "The admin app"])[0] == "defer"
    got = cardcases.question(tmp_path, monkeypatch)
    assert got["telegram"] == "Which sign-in should I use on the tracker login page?"
    assert got["console"]["takes_words"] and got["console"]["answers"] == ["The team account", "My own account"]


def test_every_run_is_told_his_own_request_is_his_yes():
    rule = outcomes.OWN_REQUEST_IS_HIS_YES
    assert rule in outcomes.ASK_DESCRIPTION
    assert rule in executor.RUN_ENDINGS and rule in executor.EXECUTOR_SYSTEM_OUTCOMES
    for words in ("never ask whether to do it", "only the merge waits for his yes", "a send, a merge, a delete",
                  "kind \"input\""):
        assert words in rule
    assert "never ask him whether to make it" in codework.GUIDANCE


# ---------------------------------------------------------------------------------------------
# the gate rule that sent the 2026-12-15 run to ask: a guarded repo named by the task, not the message
# ---------------------------------------------------------------------------------------------

def _guarded(manager, monkeypatch, title, message, notes=()):
    monkeypatch.setattr(codework, "_GUARDED_WORD", "tail")
    monkeypatch.setattr(workactions, "dev_available", lambda: True)
    monkeypatch.setattr(codework, "resolve_repo", AsyncMock(return_value=("club-org/tail-api", "")))
    launched = []
    monkeypatch.setattr(codework, "launch", lambda *a, **k: launched.append(a))
    from inkbox_claude.gate import agentmux
    monkeypatch.setattr(agentmux, "reserve", lambda kind, key: f"code-{key}")
    tid = manager.store.create_task(title, [])["id"]
    req = manager.store.create_request(chat_id="owner", sender="owner", sender_name="", mode="telegram", subject="",
                                       original_message=message, summary=title, scopes=[], prompt=message,
                                       state="running", task_id=tid)
    for kind, text in notes:
        manager.store.task_event(tid, kind, text, chat_id="owner", request_id=req.id)
    said = asyncio.run(codework.start({"repo": "tail-api", "change": "Add finer filters to the Orders page."},
                                      manager, req, from_owner=True))
    return said, launched


def test_a_follow_up_on_a_task_that_names_the_app_starts_the_change(manager, monkeypatch):
    said, launched = _guarded(manager, monkeypatch, "Build the Orders page in Tail",
                              "for the orders page please add finer filters. send update when done")
    assert said.startswith("Started:") and launched


def test_work_that_names_the_app_nowhere_asks_which_app_never_whether(manager, monkeypatch):
    said, launched = _guarded(manager, monkeypatch, "Orders page filters",
                              "for the orders page please add finer filters. send update when done")
    assert not launched
    assert "which app he means" in said and "never ask whether to do the work" in said


def test_his_answer_to_which_app_names_the_app_and_the_change_starts(manager, monkeypatch):
    # 2026-12-29: asked which app's task manager, he picked the app on the card; the work was refused again because
    # his answer is kept as a note on the task and only messages were read.
    said, launched = _guarded(manager, monkeypatch, "Orders page filters",
                              "for the orders page please add finer filters. send update when done",
                              notes=[("approved", codework.ANSWER_NOTE + "Tail")])
    assert said.startswith("Started:") and launched


def test_a_note_that_is_not_his_answer_never_names_the_app(manager, monkeypatch):
    said, launched = _guarded(manager, monkeypatch, "Orders page filters",
                              "for the orders page please add finer filters. send update when done",
                              notes=[("approved", "Granted access to read Tail."),
                                     ("request", "Asked: which app, Tail or Harbor?"),
                                     ("outbound", codework.ANSWER_NOTE + "Tail")])
    assert not launched and "which app he means" in said

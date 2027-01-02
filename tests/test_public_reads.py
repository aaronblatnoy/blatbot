"""A public read never asks the owner, whoever asked for it (2026-12-24).

The owner: "any public read shouldn't even think to ask me", "any public read automatically is permitted", "from
anybody". What happened: a teammate asked the assistant plain questions about itself; the writer had been told every
request from someone else is shown to the owner first, so it said it would check with him, and each question became a
card reading only "I would read public web pages."
"""
import asyncio
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import manager as gm, permhook, publicread, scopes, settings, toolclass
from inkbox_claude.gate.router import Router, RouterOutput, RouterRequest
from inkbox_claude.gate.store import Request
from test_follow_up_joins import JudgePicker
from test_gate import FakeExecutor
from test_group_plain_talk import OWNER_TG, _group_meta, _manager
from tests.quiet import until_quiet

ASK = "how does the assistant work"
ANSWER = "Dana, it reads a message, looks up what it needs and answers."
DEFER = RouterOutput(reply="I'll confirm that with Robin and get back to you.", needs_owner=True)


class PublicPicker(JudgePicker):
    def __init__(self, public):
        super().__init__()
        self.public, self.asked = public, []

    async def judge_public_read(self, *, message, history):
        self.asked.append(message)
        said = self.public(message) if callable(self.public) else self.public
        return {"public": said, "p": 0.9 if said else 0.1}


class Writer:
    def __init__(self, out):
        self.next = out

    async def plain_talk(self, **kw):
        return Router.PLAIN_TALK_SENTINEL

    async def plan_query(self, **kw):
        return None

    async def route(self, **kw):
        if kw.get("action") is False and self.next.reply is None:
            return RouterOutput(reply=ANSWER)           # wording the result, when it never deferred
        return self.next.model_copy(deep=True)


@pytest.fixture
def gate(tmp_path, monkeypatch):
    for k in ("GATE_GROUP_PLAIN_TALK", "GATE_PUBLIC_SCOPES", "GATE_PUBLIC_READS_PER_HOUR"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GATE_MAX_PARALLEL_RUNS", "4")
    monkeypatch.setattr(gm.graphmem, "enabled", lambda: False)
    m, sent = _manager(tmp_path, Router.PLAIN_TALK_SENTINEL)
    m.executor = FakeExecutor()
    m.executor.result = {"ok": True, "summary": ANSWER, "tool_calls": ["WebSearch"],
                         "raw": ANSWER}
    m.router_defines_requests = True

    def use(out, public=True):
        m.router, m.task_picker = Writer(out), PublicPicker(public)
        return m
    return SimpleNamespace(m=m, sent=sent, use=use)


def rows(m):
    with m.store._lock:
        ids = [int(r["id"]) for r in m.store._db.execute("SELECT id FROM requests ORDER BY id").fetchall()]
    return [m.store.get_request(i) for i in ids]


def told(t, chat):
    return [x[1] for x in t.sent if x[0] == chat]


def cards(t):
    return [x for x in t.sent if (x[3] or {}).get("ask_request_id")]


async def say(m, text, user="4242", name="Dana Ruiz", group=True):
    s = m.get("tg:-100" if group else f"tg:{user}")
    meta = {**_group_meta(user), "contact": {"name": name}}
    if group:
        meta["group_title"] = "Harbor Team"
    else:
        meta.pop("group_title", None)
        meta.update(conversation_kind="direct", telegram_chat_id=user, to=user, sender=f"telegram:{user}")
    await s.handle_inbound(text, "telegram", meta)
    for _ in range(200):
        await asyncio.sleep(0.01)
        if all(r.state not in ("approved", "running") for r in rows(m)):
            break
    await until_quiet()        # the run is over; what it found is still on its way to the person who asked


def teammate(m, user="4242", held=("memory_read",)):
    m.store.set_role("helper", list(held))
    person = m.store.create_person(display="Dana Ruiz", role="helper")
    m.store.add_contact(person["id"], "telegram", f"telegram:{user}", source="test")


# -- (a) the owner, (b) a teammate in a group, (c) someone unknown -------------------------------------------------

def test_the_owner(gate):
    m = gate.use(RouterOutput(request=RouterRequest(prompt=ASK, scopes=["web"], summary="Look it up")))
    asyncio.run(say(m, ASK, user=OWNER_TG, name="Robin", group=False))
    assert m.store.pending() == [] and cards(gate) == []


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("group", [True, False])
@pytest.mark.parametrize("out", [
    DEFER,                                                             # it said it would check with him: no request
    RouterOutput(reply="I'll ask Robin.", needs_owner=True,             # more access than the question needs
                 request=RouterRequest(prompt=ASK, scopes=["host_read", "web"], summary="Look it up")),
    RouterOutput(request=RouterRequest(prompt=ASK, scopes=["calendar"], summary="Look it up")),
])
def test_someone_else(gate, known, group, out):
    m = gate.use(out)
    if known:
        teammate(m)
    asyncio.run(say(m, ASK, group=group))
    req, = rows(m)
    assert req.state == "done"
    assert set(req.scopes) <= set(scopes.free_for_anyone()) | ({"memory_read"} if known else set())
    assert publicread.marked(req) and not (req.status or {}).get("owner_deferral")
    assert m.store.pending() == [] and cards(gate) == []
    # The writer here defers every time it is asked, also when it words the result: they still get the answer.
    said = told(gate, "tg:-100" if group else "tg:4242")
    assert any(ANSWER in x for x in said)
    assert not any("confirm that with" in x or "ask Robin" in x for x in said)


def test_the_writers_word_stands_in_when_the_judgment_has_no_reading(gate):
    m = gate.use(RouterOutput(reply="One moment.", needs_owner=True, public_read=True), public=None)
    asyncio.run(say(m, ASK))
    assert [r.state for r in rows(m)] == ["done"] and cards(gate) == []


def test_a_public_question_does_not_wait_behind_one_that_does(gate):
    m = gate.use(DEFER, public=lambda text: "work" in text)
    asyncio.run(say(m, "what is Robin doing tomorrow"))
    held, = m.store.pending()
    m.task_picker.belongs_to(held.id)
    asyncio.run(say(m, ASK))
    assert [r.id for r in m.store.pending()] == [held.id] and len(cards(gate)) == 1
    assert not (m.store.get_request(held.id).status or {}).get("follow_ups")
    assert rows(m)[-1].state == "done" and rows(m)[-1].id != held.id


def test_plain_talk_that_defers_a_public_question_is_looked_up(gate):
    m = gate.use(DEFER)

    async def talk(**kw):
        return "I'll confirm that with Robin."
    m.router.plain_talk = talk
    asyncio.run(say(m, ASK))
    assert [r.state for r in rows(m)] == ["done"] and cards(gate) == []


def test_the_hourly_limit_answers_the_asker_and_never_him(gate, monkeypatch):
    monkeypatch.setenv("GATE_PUBLIC_READS_PER_HOUR", "1")
    m = gate.use(DEFER)
    asyncio.run(say(m, ASK, group=False))
    asyncio.run(say(m, ASK + " with groups", group=False))
    assert len(rows(m)) == 1 and m.store.pending() == [] and cards(gate) == []
    assert any(x[0] == "tg:4242" and x[1] == publicread.LIMIT_LINE for x in gate.sent)


def test_a_public_lookup_that_ends_badly_is_told_to_the_asker(gate):
    m = gate.use(DEFER)
    m.executor.result = {"ok": False, "summary": "Should I try again?", "raw": "", "outcome": "none"}
    asyncio.run(say(m, ASK))
    assert m.store.pending() == [] and cards(gate) == []


# -- what is not public keeps its rule -----------------------------------------------------------------------------

def test_his_private_answer_still_waits_for_him(gate):
    m = gate.use(DEFER, public=False)
    asyncio.run(say(m, "what is Robin working on tomorrow"))
    req, = m.store.pending()
    assert req.status["owner_deferral"] and cards(gate)


def test_his_mail_for_a_teammate_still_waits_for_him(gate):
    m = gate.use(RouterOutput(request=RouterRequest(prompt="Read his mail", scopes=["marlow_email_read"],
                                                    summary="Read mail")), public=False)
    teammate(m)
    asyncio.run(say(m, "what did the dean email Robin"))
    req, = m.store.pending()
    assert req.status["outside_roles"] == ["marlow_email_read"]


def test_no_lookups_without_him_is_still_his_to_set(gate, monkeypatch):
    monkeypatch.setenv("GATE_PUBLIC_SCOPES", "none")
    m = gate.use(DEFER)
    asyncio.run(say(m, ASK))
    assert len(m.store.pending()) == 1


# -- the calls -----------------------------------------------------------------------------------------------------

ALLOWED = ["WebSearch", "mcp__host__request_access", permhook.outcomes.ASK_TOOL, "mcp__playwright__browser_navigate"]


def request(**status):
    return Request(id=1, chat_id="tg:-100", sender="telegram:4242", sender_name="Dana Ruiz", mode="telegram",
                   subject="", original_message=ASK, summary="Look it up", scopes=["web"], prompt=ASK,
                   prompt_sha256="", state="running", revision=0, status=status, raw_output=None, created_at=0.0, updated_at=0.0)


def decide(name, args=None, allowed=ALLOWED, from_owner=False, **status):
    return permhook.decide(request(**status), name, args or {}, allowed, from_owner=from_owner, protected=[],
                           manager=None, confirm_sends=True, owner_handle=lambda *a: False)


@pytest.fixture
def addresses(monkeypatch):
    monkeypatch.setattr(publicread, "_resolved", {})
    monkeypatch.setattr(publicread, "_lookup", lambda h: {"inside.example.com": ["172.16.0.8"]}.get(h, ["93.184.215.14"]))


@pytest.mark.parametrize("name", sorted(publicread.TOOLS))
def test_every_public_tool_is_a_read_and_runs_for_anyone(name):
    assert toolclass.class_of(name).cls == toolclass.READ
    assert decide(name, allowed=[])[0] == "allow"
    server = toolclass.server_of(name)
    assert server not in ("host", "inkbox") and "google" not in server and "github" not in server


def test_the_public_scope_holds_only_public_tools():
    assert publicread.SCOPE in scopes.public_scopes()
    assert set(scopes.SCOPES[publicread.SCOPE]["tools"]) <= publicread.RECORD_TOOLS


@pytest.mark.parametrize("url,public", [
    ("https://example.com/a", True), ("http://example.com:8080/a?page=2", True), ("https://93.184.215.14/", True),
    ("http://localhost:8771/console", False), ("http://127.0.0.1/", False), ("http://[::1]/", False),
    ("http://[::ffff:127.0.0.1]/", False), ("http://box/", False), ("http://box" + ".ts" + ".net/", False),
    ("http://169.254.169.254/latest", False), ("https://inside.example.com/", False), ("file:///etc/hosts", False),
    ("https://dana:pw@example.com/", False), ("https://example.com/f?access_token=abc", False), ("", False),
])
def test_what_a_public_address_is(addresses, url, public):
    assert publicread.public_url(url) is public


def test_an_address_on_his_network_is_refused_to_others_and_never_asked(addresses):
    go = "mcp__playwright__browser_navigate"
    assert decide(go, {"url": "https://example.com/"})[0] == "allow"
    said, _, kind = decide(go, {"url": "http://inside.example.com:8771/"})
    assert (said, kind) == ("deny", "private_address")


def test_a_public_lookup_never_asks_him(addresses):
    for name, args in ((permhook.outcomes.ASK_TOOL, {"question": "Is there a logo?", "kind": "input"}),
                       ("mcp__host__request_access", {"access": ["memory_read"], "why": "To look."})):
        said, why, _ = decide(name, args, allowed=ALLOWED + [name], public_read=True)
        assert said == "deny" and "Do not ask" in why
        assert decide(name, args, allowed=ALLOWED + [name])[0] == "defer" or name.endswith("request_access")


def test_a_run_kept_off_the_web_for_an_email_stays_off(monkeypatch):
    from inkbox_claude.gate import mailwork
    monkeypatch.setattr(mailwork, "no_web", lambda req: True)
    assert decide("WebSearch", allowed=[])[0] == "deny"


@pytest.mark.parametrize("marked", [True, False])
def test_a_hard_write_is_still_held_whoever_asks(marked):
    name = "mcp__inkbox__inkbox_send_email"
    status = {"public_read": True} if marked else {}
    said = decide(name, {"to": ["lee@example.com"], "subject": "Hi", "text": "Hello"}, allowed=[name], **status)
    assert said[0] == "defer"


def test_the_limit_is_a_setting():
    assert settings.spec("GATE_PUBLIC_READS_PER_HOUR")["default"] == 30


def test_a_question_about_itself_is_pointed_at_its_published_source(monkeypatch):
    monkeypatch.delenv("ASSISTANT_SOURCE_URL", raising=False)
    assert "source" not in publicread.note().split("tell them that plainly.")[1]
    monkeypatch.setenv("ASSISTANT_SOURCE_URL", "https://example.com/assistant")
    assert "https://example.com/assistant" in publicread.note()

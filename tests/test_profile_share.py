"""One copy of a browser-profile connection for the whole gateway (gate/profilehold.py), and what a
run says when a live read still cannot be made.

2026-12-09: a question about coursework asked in a group failed because every call of the run's own
LMS server answered profile_in_use: the gateway's feed had the one browser profile open through its
long-lived server, so the assistant's background reading locked out its own answers. The run then
promised to retry later while the feed had read the answer two minutes earlier.

Covered here: runs and feed reads go through the same pool worker (no second copy of the server);
a profile lent to a coding session is waited out, not failed after one try; a live read that cannot
be made hands the run the feed's own recent read with its age, and the run may not set a retry
timer for it; an isolated browser server and a remote server are left alone. Fake servers, fake
pool, fictional data only; nothing is launched and nothing is sent."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import feeds, hosttools, jevagent, profilehold

LMS = {"command": "/opt/lms/bin/python", "args": ["-m", "lms_mcp.server"]}
ISOLATED = {"command": "npx", "args": ["-y", "@playwright/mcp", "--isolated"]}
REMOTE = {"type": "http", "url": "https://example.invalid/mcp"}


def _text(res):
    return profilehold.result_text(res)


class FakeSession:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    async def call_tool(self, name, arguments=None):
        self.calls.append((name, dict(arguments or {})))
        t = profilehold._types()
        text = self.answers.pop(0) if self.answers else '{"items": []}'
        return profilehold.tool_result([t.TextContent(type="text", text=text)], False)

    async def list_tools(self):
        t = profilehold._types()
        return t.ListToolsResult(tools=[t.Tool(name="lms_whats_due", description="what is due",
                                               inputSchema={"type": "object", "properties": {}})])


class FakeWorker:
    schemas: dict = {}

    def __init__(self, session):
        self.session = session

    async def request(self, fn):
        return await fn(self.session)


class FakePool:
    """Counts how many copies of each server were started: the point is that it stays one."""

    def __init__(self, answers=()):
        self.session = FakeSession(answers)
        self.started = {}
        self.dropped = []

    async def get(self, server, cfg):
        self.started[server] = self.started.get(server, 0) or 1
        return FakeWorker(self.session)

    async def drop(self, server):
        self.dropped.append(server)


@pytest.fixture
def fake_pool(monkeypatch):
    pool = FakePool()
    monkeypatch.setattr(jevagent, "pool", lambda: pool)
    monkeypatch.setattr(profilehold, "holders", lambda server, spec=None, **kw: [])
    profilehold._LENT.clear()
    profilehold.SERVED_FROM_STORE.clear()
    feeds._SNAPSHOTS.clear()
    yield pool
    profilehold._LENT.clear()
    profilehold.SERVED_FROM_STORE.clear()
    feeds._SNAPSHOTS.clear()


def _lms_catalog(monkeypatch):
    monkeypatch.setattr(feeds.feedspecs, "catalog", lambda: [
        ("coursework", "LMS", "School", "school", "lms"),
        ("overdue", "Overdue coursework", "School", "school", "lms"),
        ("mail", "Mail", "Mail", "mail", "some-mail")])


# --- which connections are shared -------------------------------------------------------------

def test_only_a_local_profile_server_is_shared():
    assert profilehold.shareable("brightspace", LMS)
    assert not profilehold.shareable("playwright", ISOLATED)       # throw-away profile per copy
    assert not profilehold.shareable("quickbooks", REMOTE)         # one remote process already
    assert not profilehold.shareable("github", {"command": "gh-mcp"})


def test_a_server_naming_a_profile_directory_counts_too():
    spec = {"command": "python", "args": ["-m", "crm_browser"], "env": {"CRM_PROFILE_DIR": "/data/p"}}
    assert profilehold.shareable("crm-browser", spec, {"crm-browser": spec})


# --- runs and the feed use one copy -----------------------------------------------------------

@pytest.mark.asyncio
async def test_a_run_and_the_feed_go_through_the_same_copy(fake_pool):
    fake_pool.session.answers = ['{"items": [{"name": "Essay"}]}', '{"items": [{"name": "Essay"}]}']
    server = profilehold.shared_server("brightspace", LMS, request_id=101)
    assert server["type"] == "sdk" and server["name"] == "brightspace"
    inst = server["instance"]
    t = profilehold._types()
    listed = await jevagent._call_server(inst, "tools/list", t.ListToolsRequest, None)
    assert [tool.name for tool in listed.tools] == ["lms_whats_due"]
    started = time.monotonic()
    res = await jevagent._call_server(inst, "tools/call", t.CallToolRequest,
                                      t.CallToolRequestParams(name="lms_whats_due", arguments={"days": 7}))
    assert "Essay" in _text(res) and not profilehold.is_error(res)
    assert time.monotonic() - started < 2          # the normal case answers at once
    box = jevagent.ToolBox(None, {"brightspace": LMS})
    feed_text = await box.call("mcp__brightspace__lms_whats_due", {"days": 7})
    assert "Essay" in feed_text
    assert fake_pool.started == {"brightspace": 1}
    assert [c[0] for c in fake_pool.session.calls] == ["lms_whats_due", "lms_whats_due"]


@pytest.mark.asyncio
async def test_the_executor_swaps_in_the_shared_copy(monkeypatch):
    from inkbox_claude.gate import executor
    monkeypatch.setattr(executor, "_USER_MCP_SERVERS", {"brightspace": LMS, "playwright": ISOLATED})
    swapped = {}
    for name, spec in {"brightspace": LMS, "playwright": ISOLATED}.items():
        swapped[name] = (profilehold.shared_server(name, spec, request_id=7)
                         if profilehold.shareable(name, spec, executor._USER_MCP_SERVERS) else spec)
    assert swapped["brightspace"]["type"] == "sdk"
    assert swapped["playwright"] is ISOLATED


# --- a held profile is waited out ------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_profile_lent_to_a_coding_session_is_waited_for(fake_pool):
    profilehold.lend("brightspace", "blatbot-code-1", seconds=0.3)
    started = time.monotonic()
    res = await profilehold.shared_call("brightspace", LMS, "lms_whats_due", {}, wait=5, every=0.05)
    assert not profilehold.is_error(res) and time.monotonic() - started >= 0.25


@pytest.mark.asyncio
async def test_a_profile_held_past_the_wait_names_the_holder(fake_pool):
    profilehold.lend("brightspace", "blatbot-code-2", seconds=30)
    res = await profilehold.shared_call("brightspace", LMS, "lms_whats_due", {}, wait=0.1, every=0.05)
    assert profilehold.is_error(res) and _text(res).startswith(profilehold.PROFILE_IN_USE)
    assert "blatbot-code-2" in _text(res)
    assert fake_pool.session.calls == []


@pytest.mark.asyncio
async def test_a_profile_in_use_answer_is_retried_inside_the_wait(fake_pool):
    fake_pool.session.answers = ["profile_in_use: the browser profile is already in use", '{"items": []}']
    res = await profilehold.shared_call("brightspace", LMS, "lms_whats_due", {}, wait=2, every=0.05)
    assert not profilehold.is_error(res) and profilehold.PROFILE_IN_USE not in _text(res)
    assert len(fake_pool.session.calls) == 2


@pytest.mark.asyncio
async def test_a_coding_session_that_needs_the_profile_gets_it(fake_pool, monkeypatch, tmp_path):
    from inkbox_claude.gate import agentmux
    monkeypatch.setattr(agentmux, "tmux_bin", lambda: "/usr/bin/tmux")
    monkeypatch.setattr(agentmux, "sweep", lambda: None)
    monkeypatch.setattr(agentmux, "live_sessions", lambda: {})
    monkeypatch.setattr(agentmux, "_folder", lambda name: tmp_path / name)

    def boom(*a, **k):
        raise agentmux.AgentMuxError("stop here")
    monkeypatch.setattr(agentmux, "_start_sync", boom)
    with pytest.raises(agentmux.AgentMuxError):
        await agentmux.start(name="blatbot-code-3", cwd=str(tmp_path), prompt="read the LMS", env={},
                             connections={"brightspace": LMS, "github": {"command": "gh-mcp"}})
    assert fake_pool.dropped == ["brightspace"]
    assert profilehold._lent("brightspace") == "blatbot-code-3"


# --- when the live read cannot be made, the run answers from the feed's own read -------------

def _seed_snapshot(now):
    feeds._SNAPSHOTS["coursework"] = (now - 120, [
        {"key": "due:aaa", "title": "Problem set 9", "when": "2026-12-11T04:59:00Z", "detail": "Statistics"},
        {"key": "news:bbb", "title": "Room change", "when": "2026-12-08T15:00:00Z", "detail": "Statistics"},
        {"key": "due:ccc", "title": "Reading quiz", "when": "2026-12-10T16:00:00Z", "detail": "Economics"}])
    feeds._SNAPSHOTS["overdue"] = (now - 900, [
        {"key": "overdue:ddd", "title": "Lab report", "when": "2026-12-07T04:59:00Z", "detail": "Biology",
         "due_date": "2026-12-07T04:59:00Z"}])


def test_the_stored_read_lists_due_items_with_dates_and_freshness(monkeypatch):
    _lms_catalog(monkeypatch)
    now = 1796950000.0      # a fixed instant; the snapshot is two minutes older
    _seed_snapshot(now)
    text = feeds.snapshot_text("lms", now=now)
    assert "LMS (read at" in text and "2 minutes ago" in text
    assert "Overdue coursework (read at" in text and "15 minutes ago" in text
    quiz, pset = text.index("Reading quiz"), text.index("Problem set 9")
    assert quiz < pset < text.index("Room change")            # due items first, soonest first
    assert "| due " in text and "OVERDUE, was due" in text
    assert feeds.snapshot_text("some-other-server", now=now) == ""


def test_a_read_older_than_two_days_is_not_offered(monkeypatch):
    _lms_catalog(monkeypatch)
    feeds._SNAPSHOTS.clear()
    feeds._SNAPSHOTS["coursework"] = (time.time() - 3 * 86400, [{"key": "due:x", "title": "Old", "when": ""}])
    assert feeds.snapshot_text("lms") == ""


@pytest.mark.asyncio
async def test_a_failed_live_read_hands_the_run_the_stored_read(fake_pool, monkeypatch):
    _lms_catalog(monkeypatch)
    _seed_snapshot(time.time())
    monkeypatch.setenv("GATE_PROFILE_RUN_WAIT_S", "0.1")
    profilehold.lend("lms", "blatbot-code-4", seconds=30)
    inst = profilehold.shared_server("lms", LMS, request_id=202)["instance"]
    t = profilehold._types()
    res = await jevagent._call_server(inst, "tools/call", t.CallToolRequest,
                                      t.CallToolRequestParams(name="lms_whats_due", arguments={}))
    text = _text(res)
    assert not profilehold.is_error(res)
    assert "LIVE READ DID NOT ANSWER" in text and "Problem set 9" in text and "Lab report" in text
    assert "Do not set a follow-up" in text
    assert profilehold.served_from_store(202)


def test_a_run_holding_the_stored_read_may_not_set_a_retry(fake_pool, monkeypatch):
    profilehold.SERVED_FROM_STORE[303] = time.time()
    monkeypatch.setenv("GATE_FOLLOWUPS", "1")
    from inkbox_claude.gate import settings
    settings.invalidate()
    req = SimpleNamespace(id=303, schedule_id=None, scopes=["lms_read"], status={}, chat_id="tg:-1001",
                          sender="telegram:1")
    store = SimpleNamespace(followups_available=True)
    out = hosttools.set_followup({"note": "retry the LMS", "in_minutes": 15}, SimpleNamespace(store=store), req)
    assert out.startswith("No follow-up: you already have the answer")


@pytest.mark.asyncio
async def test_a_good_live_read_is_returned_untouched(fake_pool, monkeypatch):
    _lms_catalog(monkeypatch)
    _seed_snapshot(time.time())
    fake_pool.session.answers = ['{"items": [{"name": "Live essay"}]}']
    inst = profilehold.shared_server("lms", LMS, request_id=404)["instance"]
    t = profilehold._types()
    res = await jevagent._call_server(inst, "tools/call", t.CallToolRequest,
                                      t.CallToolRequestParams(name="lms_whats_due", arguments={}))
    assert "Live essay" in _text(res) and "LIVE READ" not in _text(res)
    assert not profilehold.served_from_store(404)


def test_a_feed_poll_keeps_its_snapshot_in_the_store(tmp_path):
    from inkbox_claude.gate.store import Store
    store = Store(str(tmp_path / "gate.db"))
    items = [{"key": "due:1", "title": "Essay", "when": "2026-12-12T04:59:00Z", "detail": "Writing"}]
    feeds.save_snapshot(store, "coursework", items, 1796900000.0)
    feeds._SNAPSHOTS.clear()
    taken, got = feeds.snapshot("coursework", store)
    assert taken == 1796900000.0 and got[0]["title"] == "Essay"


@pytest.mark.asyncio
async def test_a_dry_chat_run_goes_through_the_executor_and_sends_nothing(tmp_path, fake_pool):
    from test_gate import make_manager
    from inkbox_claude.gate import dryrun
    m, sent = make_manager(tmp_path)
    seen = {}

    class Exec:
        manager = None

        async def run(self, req, model=None, from_owner=False, resume_session=None, **kw):
            seen["req"] = req
            profilehold.CALLS.setdefault(req.id, []).append({"tool": "mcp__lms__lms_whats_due", "seconds": 0.4,
                                                             "live": True, "why": "", "chars": 10, "head": "[]"})
            try:
                await self.manager.send("dry:run", "hello", "console", {})
            except RuntimeError as exc:
                seen["send"] = str(exc)
            return {"ok": True, "tool_calls": ["mcp__lms__lms_whats_due"], "final_status": "Nothing due."}
    m.executor = Exec()
    out = await dryrun.chat_run(m, "what is due this week?", ["lms_read"])
    assert seen["req"].id < 0 and seen["send"] == "a dry run cannot send"
    assert out["run"]["ok"] and out["said"] == "Nothing due."
    assert out["shared_calls"][0]["tool"] == "mcp__lms__lms_whats_due"
    assert sent == [] and m.store.requests_in_state("running") == []


@pytest.mark.asyncio
async def test_listing_tools_while_lent_does_not_restart_the_gateway_copy(fake_pool):
    first = await profilehold.shared_list("brightspace", LMS)
    fake_pool.started.clear()
    profilehold.lend("brightspace", "blatbot-code-5", seconds=30)
    again = await profilehold.shared_list("brightspace", LMS)
    assert again is first and fake_pool.started == {}

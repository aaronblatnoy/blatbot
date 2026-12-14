"""Granola meeting notes in the brain (gate/meetingnotes.py, the `meeting` episode kind in
gate/episodes.py, the feed hook and retry pacing in gate/feeds.py, the token on every request in
gate/mcphttp.py). Every meeting, person and address here is invented; Granola is a fake answered in
memory and nothing reaches a live service."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.console import brain
from inkbox_claude.gate import episodes as E, feeds, feedspecs, hosttools, mcphttp, meetingnotes as M, prepare, settings
from inkbox_claude.gate.store import Store

NOW = 1_765_000_000.0
LONG = "\n".join(f"- point {i}: the pilot moves to the second site once the vendor signs" for i in range(900))


def _meeting(nid, title, at, updated, summary="", notes="", people="", listing=False):
    head = (f'<meeting id="{nid}" title="{title}" meeting_at="{at}" created_at="{at}" updated_at="{updated}"'
            + ('' if listing else f' url="https://notes.granola.ai/d/{nid}?utm_source=mcp"') + '>')
    if listing:
        return head + "\n<note_headers>\nNext Steps\n</note_headers>\n</meeting>"
    private = f"<private_notes>\n{notes}\n</private_notes>" if notes else '<private_notes status="empty" />'
    return (head + f"\n<known_participants>\n{people}\n</known_participants>\n<folders />\n{private}\n"
            f"<summary>\n{summary}\n</summary>\n<context_for_agents>\nProjects:\n- **Pilot** (active)\n"
            "</context_for_agents>\n<attachments/>\n</meeting>")


class Granola:
    """The three read tools, answered from a dict of notes."""

    def __init__(self, transcripts="refuse"):
        self.notes, self.calls, self.transcripts = {}, [], transcripts

    def put(self, nid, title, at, updated, **kw):
        self.notes[nid] = dict(nid=nid, title=title, at=at, updated=updated, **kw)

    async def __call__(self, tool, args):
        self.calls.append((tool, dict(args)))
        if tool == M.LIST_TOOL:
            rows = "\n\n".join(_meeting(n["nid"], n["title"], n["at"], n["updated"], listing=True)
                               for n in self.notes.values() if n["updated"] > str(args.get("updated_after") or ""))
            return ('<pagination has_more="false" total_count="1" completion_status="exhausted" />\n'
                    f'<meetings_data connected_user_email="owner@example.com" count="1">\n{rows}\n</meetings_data>')
        if tool == M.READ_TOOL:
            rows = "\n\n".join(_meeting(**self.notes[i]) for i in args["meeting_ids"] if i in self.notes)
            return f'<connected_user_email>owner@example.com</connected_user_email>\n<meetings_data count="1">\n{rows}\n</meetings_data>'
        if tool == M.TRANSCRIPT_TOOL:
            if self.transcripts == "refuse":
                raise RuntimeError("Transcripts are only available to paid Granola tiers.")
            text = self.transcripts
            off = int(args.get("offset") or 0)
            page = text[off:off + 10]
            more = off + len(page) < len(text)
            return json.dumps({"transcript": page, "total_chars": len(text), "truncated": more,
                               **({"next_offset": off + len(page)} if more else {})})
        raise AssertionError(tool)


@pytest.fixture(autouse=True)
def quiet_graph(monkeypatch):
    monkeypatch.setattr("inkbox_claude.instance.OWNER_NAME", "Sam Owner")
    monkeypatch.setenv("OWNER_NAME", "Sam Owner")
    monkeypatch.setattr(M, "_graph_on", lambda: False)
    monkeypatch.delenv("ACCOUNT_LEDGER_EXCLUDE", raising=False)


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "notes.db"))
    yield s
    s._db.close()


def _granola():
    g = Granola()
    g.put("not_pilot1", "Pilot review with Dana", "2026-11-20T15:00:00-05:00", "2026-11-20T15:40:00-05:00",
          summary="### Decisions\n\n- Start the pilot at the second site\n" + LONG,
          notes="ask Dana about the vendor contract",
          people="Sam Owner (note creator) from Acme (sam@example.com), Dana Whitfield from Acme (dana@example.com)")
    return g


def test_a_note_becomes_one_episode_read_whole(store):
    g = _granola()
    counts = asyncio.run(M.sync(store, NOW, g))
    assert counts["new"] == 1 and M.count(store) == 1
    found = E.find(store, q="vendor signs")["episodes"]
    assert [e["id"] for e in found] == ["n-not_pilot1"]
    ep = found[0]
    assert ep["kind"] == "meeting" and ep["graph"] == "granola-not_pilot1"
    assert ep["who"] == {"name": "Sam Owner", "role": "owner"}
    assert ep["where"]["channel"] == "granola" and ep["where"]["logo"] == "granola.ai"
    assert ep["line"] == "Pilot review with Dana" and ep["at"] == M._epoch("2026-11-20T15:00:00-05:00")
    # The whole note: title, when, who, link, summary and his own notes. Nothing is cut.
    text = ep["text"]
    assert text.startswith("Pilot review with Dana\nHeld Fri 2026-11-20 15:00 ET\n")
    assert "Attendees: Sam Owner from Acme (sam@example.com); Dana Whitfield from Acme (dana@example.com)" in text
    assert "Note: https://notes.granola.ai/d/not_pilot1\n" in text and "utm_source" not in text
    assert LONG in text and "point 899" in text and len(text) > 60000
    assert "My notes\nask Dana about the vendor contract" in text
    assert ep["link"] == "https://notes.granola.ai/d/not_pilot1" and len(ep["attendees"]) == 2
    # Opened by its handle or by the name a fact carries; found by who attended and by date.
    assert E.get(store, "n-not_pilot1")["text"] == text
    assert E.get(store, "granola-not_pilot1")["id"] == "n-not_pilot1"
    assert [e["id"] for e in E.find(store, person="Dana")["episodes"]] == ["n-not_pilot1"]
    assert E.find(store, since="2026-11-21")["episodes"] == []
    assert [e["id"] for e in E.find(store, since="2026-11-20", until="2026-11-20")["episodes"]] == ["n-not_pilot1"]
    assert E.find(store, q="nothing like this")["episodes"] == []


def test_console_and_the_bots_memory_read_return_it(store):
    asyncio.run(M.sync(store, NOW, _granola()))
    page = brain.episodes(store, {"q": "pilot"})
    assert [(r["id"], r["kind"], r["line"]) for r in page["episodes"]] == [("n-not_pilot1", "meeting", "Pilot review with Dana")]
    assert page["episodes"][0]["where"] == {"label": "Granola", "channel": "granola", "chat": "", "group": False,
                                            "logo": "granola.ai"}
    opened = brain.episode(store, "n-not_pilot1")["episode"]
    assert LONG in opened["text"] and opened["subject"] == "Pilot review with Dana" and "_chat" not in opened
    # The run tool: the owner's own request finds it and reads it to the end, in pages.
    listed = hosttools.memory_episodes({"query": "vendor contract"}, None, store)
    assert "episode n-not_pilot1 | meeting note (Granola)" in listed and "held Fri 2026-11-20 15:00 ET" in listed
    whole, offset = "", 0
    for _ in range(20):
        out = hosttools.memory_episodes({"episode": "n-not_pilot1", "around": 0, "offset": offset}, None, store)
        chunk = out.split("\n", 2)[2]
        if "(continues: call memory_episodes" in chunk:
            chunk, tail = chunk.rsplit("\n(continues:", 1)
            whole, offset = whole + chunk, int(tail.split("offset=")[1].split(";")[0])
            continue
        whole += chunk.replace("\n(end of this episode)", "")
        break
    assert whole == opened["text"]
    # A meeting note is the owner's: no other reader's request finds or opens one.
    assert E.find(store, q="pilot", groups=["chats:all"])["episodes"] == []
    assert E.get(store, "n-not_pilot1", groups=["chats:all"]) is None
    assert "No episode" in hosttools.memory_episodes({"episode": "n-not_pilot1"}, ["chats:all"], store)


def test_a_changed_note_updates_the_same_episode(store):
    g = Granola()
    g.put("not_sync1", "Team sync", "2026-12-12T18:15:00-05:00", "2026-12-12T18:20:00-05:00",
          people="Sam Owner (note creator) from Acme (sam@example.com)")
    asyncio.run(M.sync(store, NOW, g))
    first = E.get(store, "n-not_sync1")
    assert "has not written a summary" in first["text"]
    # Granola writes the summary a little after the meeting ends, and he retitles it.
    g.put("not_sync1", "Team sync: hiring", "2026-12-12T18:15:00-05:00", "2026-12-12T19:05:00-05:00",
          summary="- Hire two sales traders by January", people="Sam Owner (note creator) from Acme (sam@example.com)")
    counts = asyncio.run(M.sync(store, NOW + 1800, g))
    assert counts["changed"] == 1 and counts["new"] == 0 and M.count(store) == 1
    eps = E.find(store)["episodes"]
    assert [e["id"] for e in eps] == ["n-not_sync1"]
    assert eps[0]["line"] == "Team sync: hiring" and "Hire two sales traders by January" in eps[0]["text"]
    assert "has not written a summary" not in eps[0]["text"]
    row = M.get(store, "not_sync1")
    assert row["first_seen"] == NOW and row["updated_at"] == NOW + 1800
    # Nothing changed since: the note is not read again and stays one row.
    reads = len([c for c in g.calls if c[0] == M.READ_TOOL])
    again = asyncio.run(M.sync(store, NOW + 3600, g))
    assert again["new"] == again["changed"] == 0 and M.count(store) == 1
    assert len([c for c in g.calls if c[0] == M.READ_TOOL]) == reads


def test_a_refused_transcript_does_not_fail_the_note(store):
    g = _granola()
    g.put("not_two", "Second meeting", "2026-11-21T10:00:00-05:00", "2026-11-21T10:30:00-05:00", summary="- Agreed")
    counts = asyncio.run(M.sync(store, NOW, g))
    assert counts["new"] == 2 and counts["missing"] == 0
    assert M.get(store, "not_pilot1")["transcript"] is None and "Transcript" not in E.get(store, "n-not_two")["text"]
    # Refused once, it is not asked for again that day; the notes keep being stored.
    assert len([c for c in g.calls if c[0] == M.TRANSCRIPT_TOOL]) == 1
    g.put("not_three", "Third meeting", "2026-11-22T10:00:00-05:00", "2026-11-22T10:30:00-05:00", summary="- Done")
    asyncio.run(M.sync(store, NOW + 3600, g))
    assert M.count(store) == 3 and len([c for c in g.calls if c[0] == M.TRANSCRIPT_TOOL]) == 1
    # An answer in a shape this code does not know is no transcript, never a stored part of one.
    assert M.transcript_page("<transcript>partial") is None
    assert M.transcript_page(json.dumps({"transcript": None, "transcript_unavailable": "no_transcript"})) is None
    assert M.transcript_page(json.dumps({"transcript": "abc", "truncated": True})) is None


def test_a_transcript_the_plan_allows_is_stored_whole(store):
    said = "Dana: the vendor signs on Friday. " * 12
    g = Granola(transcripts=said)
    g.put("not_t", "Recorded call", "2026-11-23T10:00:00-05:00", "2026-11-23T10:30:00-05:00", summary="- Signed")
    asyncio.run(M.sync(store, NOW, g))
    assert M.get(store, "not_t")["transcript"] == said
    assert "Transcript\n" + said.strip("\n") in E.get(store, "n-not_t")["text"]


def test_patient_data_is_never_stored(store, monkeypatch):
    monkeypatch.setenv("ACCOUNT_LEDGER_EXCLUDE", "ward round")
    g = _granola()
    g.put("not_ward", "Ward round notes", "2026-11-22T10:00:00-05:00", "2026-11-22T10:30:00-05:00", summary="- x")
    counts = asyncio.run(M.sync(store, NOW, g))
    assert counts["excluded"] == 1 and M.get(store, "not_ward") is None and M.count(store) == 1
    asyncio.run(M.sync(store, NOW + 1800, g))
    assert len([c for c in g.calls if c[0] == M.READ_TOOL and "not_ward" in c[1]["meeting_ids"]]) == 1


def test_a_failed_read_raises_and_stores_nothing(store):
    async def down(tool, args):
        raise RuntimeError("401")
    with pytest.raises(RuntimeError):
        asyncio.run(M.sync(store, NOW, down))
    with pytest.raises(ValueError):
        asyncio.run(M.sync(store, NOW, AsyncMock(return_value="Error: sign in again")))
    assert M.count(store) == 0 and M.state_get(store, "cursor") == ""


def test_the_graph_learns_from_a_note_once(store):
    g = Granola()
    g.put("not_g", "Budget", "2026-12-12T18:15:00-05:00", "2026-12-12T18:20:00-05:00")
    posted = []

    def post(payload):
        posted.append(payload)
        return True
    asyncio.run(M.sync(store, NOW, g, post=post))
    assert posted == []                      # no summary yet: the graph waits for it
    g.put("not_g", "Budget", "2026-12-12T18:15:00-05:00", "2026-12-12T19:00:00-05:00", summary="- Budget approved")
    asyncio.run(M.sync(store, NOW + 1800, g, post=post))
    assert len(posted) == 1
    msg = posted[0]["messages"][0]
    assert msg["name"] == "granola-not_g" and "Budget approved" in msg["content"]
    assert msg["source_description"] == "Granola meeting notes; access owner"
    g.put("not_g", "Budget", "2026-12-12T18:15:00-05:00", "2026-12-13T09:00:00-05:00", summary="- Budget approved, in full")
    asyncio.run(M.sync(store, NOW + 3600, g, post=post))
    assert len(posted) == 1 and "in full" in E.get(store, "n-not_g")["text"]


# ---- the feed: quiet backfill, a new note's event, retries -----------------------------------------------------------
@pytest.fixture
def feed(tmp_path, monkeypatch):
    s = Store(str(tmp_path / "feeds.db"))
    settings.bind(s)
    settings.invalidate()
    monkeypatch.setenv("GATE_FEEDS", "1")
    monkeypatch.setenv("FEED_POLL_SECONDS", "60")
    monkeypatch.setenv("FEEDS_OFF", "")
    events = []

    class Gateway:
        def _ensure_inbox(self):
            return self

        def submit(self, *args, **kwargs):
            events.append((args, kwargs))

        async def send(self, *args, **kwargs):
            pass
    manager = SimpleNamespace(store=s, send_fn=Gateway().send, send_to_approver=AsyncMock())
    yield feeds.Feeds(manager), s, events, manager
    settings.bind(None)
    settings.invalidate()
    s._db.close()


def _feed_item(nid, title, at):
    return feeds.item(f"meetings:{nid}", title, at, at)


def test_backfill_is_quiet_and_a_new_note_keeps_its_event(feed, monkeypatch):
    f, store, events, manager = feed
    g = Granola()
    for i, day in enumerate(("13", "16", "18", "20")):
        g.put(f"not_old{i}", f"Old meeting {i}", f"2026-11-{day}T18:15:00-05:00", f"2026-11-{day}T19:00:00-05:00",
              summary=f"- decided thing {i}")
    monkeypatch.setattr(M, "_call", g)
    recent: list = []

    async def fetch(now):
        return [dict(it) for it in recent]
    source = feeds.Source("meetings", fetch)
    f.save("meetings", last_ok=NOW - 1800, last_poll=NOW - 1800)      # the feed has been live for days
    asyncio.run(f.poll(source, NOW))
    # The four notes the account already had are in the brain, and nobody was told: no inbox event,
    # no card, no message.
    assert M.count(store) == 4 and len(E.find(store)["episodes"]) == 4
    assert events == [] and manager.send_to_approver.await_count == 0
    assert f.state("meetings")["failures"] == 0
    # A meeting he just had: stored, and the inbox event he always got, now naming the stored episode.
    g.put("not_new", "Vendor call", "2026-12-13T12:00:00-05:00", "2026-12-13T12:40:00-05:00", summary="- Sam sends the contract")
    recent.append(_feed_item("not_new", "Vendor call", "2026-12-13T12:00:00-05:00"))
    asyncio.run(f.poll(source, NOW + 1800))
    assert M.count(store) == 5 and len(events) == 1
    args, kwargs = events[0]
    assert args[2].startswith("feed:meetings:") and args[4] == "New meetings items" and kwargs == {"kind": "external"}
    item = args[5]["items"][0]
    assert item["key"] == "meetings:not_new" and item["episode"] == "n-not_new"
    assert manager.send_to_approver.await_count == 0
    # The run it starts is told to read the stored note.
    text = prepare.prompt_for("meetings", item, "Find the action items that are his.")
    assert "memory_episodes (episode=n-not_new)" in text
    # Its summary changes later: the same episode, and no second event.
    g.put("not_new", "Vendor call", "2026-12-13T12:00:00-05:00", "2026-12-13T13:30:00-05:00", summary="- Sam sends the contract by Friday")
    asyncio.run(f.poll(source, NOW + 3600))
    assert M.count(store) == 5 and len(events) == 1
    assert "by Friday" in E.get(store, "n-not_new")["text"]


def test_a_failed_poll_is_tried_again_on_the_next_tick_not_in_an_hour(feed, monkeypatch):
    f, store, events, _ = feed
    monkeypatch.delenv("FEED_POLL_SECONDS")
    settings.invalidate()
    calls = []

    async def fetch(now):
        calls.append(now)
        if len(calls) <= 6:
            raise RuntimeError("401 Unauthorized")
        return []
    source = feeds.Source("meetings", fetch, 1800, min_interval=1800)
    monkeypatch.setattr(M, "_call", Granola())

    async def run():
        t = NOW
        await f.poll(source, t)                    # fails
        await f.poll(source, t + 15)               # the next tick: tried again
        assert calls == [t, t + 15]
        await f.poll(source, t + 30)               # then once a minute
        assert len(calls) == 2
        await f.poll(source, t + 75)
        await f.poll(source, t + 135)
        await f.poll(source, t + 195)
        assert len(calls) == 5 and f.state("meetings")["failures"] == 5
        # Five failures in a row: back to its own pace (30 minutes for meetings), never an hour.
        await f.poll(source, t + 195 + 1799)
        assert len(calls) == 5
        await f.poll(source, t + 195 + 1800)
        assert len(calls) == 6
        await f.poll(source, t + 195 + 3600)
        assert len(calls) == 7 and f.state("meetings")["failures"] == 0 and f.state("meetings")["last_error"] == ""
    asyncio.run(run())
    assert feeds.wait_for(1800, 0) == 1800 and feeds.wait_for(1800, 1) == 0 and feeds.wait_for(1800, 3) == 60
    assert feeds.wait_for(1800, 9) == 1800 and feeds.wait_for(300, 9) == 900
    assert feeds.wait_for(1800, 2, "NotSetUp") == 3600          # not set up is a state, not an error


def test_a_note_that_cannot_be_stored_fails_the_poll_and_consumes_nothing(feed, monkeypatch):
    f, store, events, _ = feed

    async def down(tool, args):
        raise RuntimeError("the connection is down")
    monkeypatch.setattr(M, "_call", down)

    async def fetch(now):
        return [_feed_item("not_x", "Call", "2026-12-13T12:00:00-05:00")]
    f.save("meetings", last_ok=NOW - 1800, last_poll=NOW - 1800)
    asyncio.run(f.poll(feeds.Source("meetings", fetch), NOW))
    assert events == [] and f.state("meetings")["failures"] == 1
    g = Granola()
    g.put("not_x", "Call", "2026-12-13T12:00:00-05:00", "2026-12-13T12:30:00-05:00", summary="- ok")
    monkeypatch.setattr(M, "_call", g)
    asyncio.run(f.poll(feeds.Source("meetings", fetch), NOW + 15))
    assert len(events) == 1 and M.count(store) == 1


def test_the_three_tools_are_reads_of_the_granola_connection():
    for tool in M.TOOLS:
        assert tool in feeds.READ_TOOLS and tool.startswith("mcp__granola__")
        assert not feedspecs.WRITE_WORD.search(tool.split("__")[-1])
    with pytest.raises(ValueError):
        asyncio.run(M._call("mcp__granola__update_summary", {}))


# ---- the sign-in: the token a request carries is the one the file holds now -------------------------------------------
def _creds(tmp_path, entry):
    p = tmp_path / "creds.json"
    p.write_text(json.dumps({"mcpOAuth": {"granola|1": entry}}))
    return str(p)


def test_a_refused_token_is_refreshed_and_the_request_sent_again(monkeypatch, tmp_path):
    far = int((NOW + 10 ** 9) * 1000)       # the file says the token is good for years
    path = _creds(tmp_path, {"serverName": "granola", "serverUrl": "https://g/mcp", "accessToken": "old",
                             "refreshToken": "r1", "expiresAt": far})
    monkeypatch.setenv("MCP_OAUTH_CREDENTIALS", path)
    refreshed = []

    def fake_refresh(entry):
        refreshed.append(entry["refreshToken"])
        return {"access_token": "new", "refresh_token": "r2", "expires_in": 21600}
    monkeypatch.setattr(mcphttp, "_refresh", fake_refresh)
    assert mcphttp.oauth_token("granola", "https://g/mcp") == "old" and refreshed == []
    bearer = mcphttp.Bearer("granola", "https://g/mcp")

    async def run():
        request = SimpleNamespace(headers={"Authorization": "Bearer stale-from-connect"})
        flow = bearer.flow(request)
        sent = await flow.__anext__()
        assert sent.headers["Authorization"] == "Bearer old"
        again = await flow.asend(SimpleNamespace(status_code=401))
        assert again.headers["Authorization"] == "Bearer new"
        with pytest.raises(StopAsyncIteration):
            await flow.asend(SimpleNamespace(status_code=200))
        # The next request carries the refreshed token straight away, and a 200 ends the flow.
        nxt = bearer.flow(SimpleNamespace(headers={}))
        assert (await nxt.__anext__()).headers["Authorization"] == "Bearer new"
        with pytest.raises(StopAsyncIteration):
            await nxt.asend(SimpleNamespace(status_code=200))
    asyncio.run(run())
    assert refreshed == ["r1"]
    saved = json.load(open(path))["mcpOAuth"]["granola|1"]
    assert saved["accessToken"] == "new" and saved["refreshToken"] == "r2"


def test_a_token_another_program_refreshed_is_picked_up_without_refreshing(monkeypatch, tmp_path):
    far = int((NOW + 10 ** 9) * 1000)
    path = _creds(tmp_path, {"serverName": "granola", "serverUrl": "https://g/mcp", "accessToken": "theirs",
                             "refreshToken": "r9", "expiresAt": far})
    monkeypatch.setenv("MCP_OAUTH_CREDENTIALS", path)
    monkeypatch.setattr(mcphttp, "_refresh", lambda entry: pytest.fail("no refresh is needed"))
    assert mcphttp.oauth_token("granola", "https://g/mcp", rejected="mine-from-this-morning") == "theirs"
    # A 401 that a refresh cannot cure is returned as it is: one try, no loop.
    bearer = mcphttp.Bearer("granola", "https://g/mcp")
    monkeypatch.setattr(mcphttp, "_refresh", lambda entry: None)

    async def run():
        flow = bearer.flow(SimpleNamespace(headers={}))
        await flow.__anext__()
        with pytest.raises(StopAsyncIteration):
            await flow.asend(SimpleNamespace(status_code=401))
    asyncio.run(run())


def test_bearer_auth_leaves_a_configured_header_alone(monkeypatch, tmp_path):
    path = _creds(tmp_path, {"serverName": "granola", "serverUrl": "https://g/mcp", "accessToken": "tok"})
    monkeypatch.setenv("MCP_OAUTH_CREDENTIALS", path)
    assert mcphttp.bearer_auth("granola", {"url": "https://g/mcp", "headers": {"Authorization": "Bearer ${KEY}"}}) is None
    assert mcphttp.bearer_auth("nobody", {"url": "https://none"}) is None
    pytest.importorskip("mcp")
    auth = mcphttp.bearer_auth("granola", {"url": "https://g/mcp"})
    assert auth is not None and hasattr(auth, "async_auth_flow")

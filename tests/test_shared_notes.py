"""Granola calls shared as links in Telegram chats (gate/sharednotes.py): noticed by the bot and on the owner's
account, read through the notes connection or the shared page, kept as one meeting episode, readable by the owner
and by whoever may read a message it was shared in. Every note, chat, person and link here is invented; Granola
and Telegram are fakes answered in memory and nothing reaches a live service."""
from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import brainaccess, episodes as E, feeds, graphmem, meetingnotes as M, sharednotes as S
from inkbox_claude.gate.store import Store

NOW = float(int(time.time())) + 3600.0   # the hook notices a stored message at the wall clock, before NOW
DOC = "11111111-2222-4333-8444-555555555555"
OTHER = "66666666-7777-4888-9999-aaaaaaaaaaaa"
OWN = "not_abcdefgh123456"
SHARE = f"https://notes.granola.ai/t/{DOC}-abcdefgh"
CHAT_A, CHAT_B, CHAT_C = "tg:-1001", "tg:-1002", "tg:-1003"


def _page(doc, title="Pilot review", summary="The pilot moves to the second site.", version=3):
    props = {"documentId": doc,
             "documentPanel": {"document": {"id": doc, "title": title, "created_at": "2025-12-01T15:00:00.000Z",
                                            "ydoc_version": version, "owner": {"id": "u1", "name": "Dana Vale"}},
                               "panel": {"id": "p1", "document_id": doc, "title": "Summary",
                                         "created_at": "2025-12-01T16:00:00.000Z",
                                         "content": {"type": "doc", "content": [
                                             {"type": "heading", "attrs": {"level": 3},
                                              "content": [{"type": "text", "text": "Next steps"}]},
                                             {"type": "bulletList", "content": [
                                                 {"type": "listItem", "content": [{"type": "paragraph", "content": [
                                                     {"type": "text", "text": summary}]}]}]}]}},
                               "links": []},
             "documentMetadata": {"creator": {"name": "Dana Vale", "email": ""},
                                  "attendees": [{"name": "Eli Stone", "email": "eli@example.org"}]}}
    payload = "7:" + json.dumps(["$", "x", None, props])
    return f'<html><script>self.__next_f.push([1,{json.dumps(payload)}])</script></html>'


SIGN_IN_PAGE = '<html><script>self.__next_f.push([1,"0:[\\"$\\",\\"div\\",null,{}]"])</script></html>'


class World:
    """The notes connection and the Granola pages, from dicts."""

    def __init__(self):
        self.own = {}                   # note id -> meetingnotes-style XML pieces
        self.pages = {}                 # doc id -> page html
        self.calls, self.fetches = [], []

    async def call(self, tool, args):
        self.calls.append((tool, dict(args)))
        if tool == M.READ_TOOL:
            ids = [i for i in args["meeting_ids"] if i in self.own]
            if not ids:
                return json.dumps({"meetings": [], "not_found": args["meeting_ids"]})
            rows = "\n".join(
                f'<meeting id="{i}" title="{self.own[i]}" meeting_at="2025-12-01T15:00:00Z" '
                f'created_at="2025-12-01T15:00:00Z" updated_at="2025-12-01T16:00:00Z" '
                f'url="https://notes.granola.ai/d/{i}"><known_participants>Sam Owner (note creator)</known_participants>'
                f'<summary>Own summary</summary></meeting>' for i in ids)
            return f'<meetings_data count="1">\n{rows}\n</meetings_data>'
        if tool == M.TRANSCRIPT_TOOL:
            raise RuntimeError("Transcripts are only available to paid Granola tiers.")
        raise AssertionError(tool)

    async def fetch(self, url):
        self.fetches.append(url)
        if "/t/" in url:
            doc = url.split("/t/", 1)[1][:36]
            return 302, f"/d/{doc}?utm_source=share", ""
        doc = url.split("/d/", 1)[1]
        page = self.pages.get(doc)
        return (200, "", page) if page is not None else (404, "", "")


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr("inkbox_claude.instance.OWNER_NAME", "Sam Owner")
    monkeypatch.setattr(M, "_graph_on", lambda: False)
    monkeypatch.setattr(brainaccess, "TEAMS", ())
    monkeypatch.delenv("ACCOUNT_LEDGER_EXCLUDE", raising=False)
    brainaccess.clear_cache()


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    s = Store(str(tmp_path / "gate.db"))
    yield s
    s._db.close()


def _run(store, world, now=NOW, manager=None):
    return asyncio.run(S.process(store, now, call=world.call, fetch=world.fetch, manager=manager))


def _say(store, chat, text):
    return store.add_message(chat, "inbound", text, "telegram")


def _can_read(store, note_id, chat):
    ep = E.get(store, f"n-{note_id}", groups=[graphmem.group_for(chat)])
    return ep is not None


def test_a_message_with_a_granola_link_makes_one_meeting_episode(store):
    w = World()
    w.pages[DOC] = _page(DOC)
    _say(store, CHAT_A, f"Dana Vale: notes from today {SHARE}?utm_source=x")
    counts = _run(store, w)
    assert counts["new"] == 1 and M.count(store) == 1
    ep = E.get(store, f"n-{DOC}")
    assert ep["kind"] == "meeting" and ep["graph"] == f"granola-{DOC}"
    assert "The pilot moves to the second site." in ep["text"] and "Eli Stone" in ep["attendees"]
    assert ep["shared"] and ep["shared"][0]["by"] == "Dana Vale"
    assert "Shared: in" in E.render(ep)
    # read from the shared page alone: the rate-limited notes connection is not asked for a note the page shows
    assert w.calls == []
    listed = E.find(store, q="pilot")["episodes"]
    assert [e["id"] for e in listed if e["kind"] == "meeting"] == [f"n-{DOC}"]


def test_the_same_link_in_two_chats_is_one_episode_read_by_both_chats_only(store):
    w = World()
    w.pages[DOC] = _page(DOC)
    _say(store, CHAT_A, f"Dana Vale: {SHARE}")
    _say(store, CHAT_B, f"Eli Stone: same call https://notes.granola.ai/d/{DOC}")
    _run(store, w)
    assert M.count(store) == 1
    assert len(S.shares_of(store, DOC)) == 2
    assert _can_read(store, DOC, CHAT_A) and _can_read(store, DOC, CHAT_B)
    assert not _can_read(store, DOC, CHAT_C)
    assert E.get(store, f"n-{DOC}", groups=[]) is None
    # what a member lists, and what the graph's facts learned from it read as
    assert [e["id"] for e in E.find(store, groups=[graphmem.group_for(CHAT_A)])["episodes"]
            if e["kind"] == "meeting"] == [f"n-{DOC}"]
    assert not [e for e in E.find(store, groups=[graphmem.group_for(CHAT_C)])["episodes"] if e["kind"] == "meeting"]
    fact = {"episodes": [f"granola-{DOC}"]}
    assert brainaccess.fact_allowed(fact, {}, {graphmem.group_for(CHAT_B)}, graphmem.group_for, False)
    assert not brainaccess.fact_allowed(fact, {}, {graphmem.group_for(CHAT_C)}, graphmem.group_for, False)
    # the owner's view says where it was shared; a member's does not
    assert len(E.get(store, f"n-{DOC}")["shared"]) == 2
    assert E.get(store, f"n-{DOC}", groups=[graphmem.group_for(CHAT_A)])["shared"] == []


def test_a_note_from_his_own_account_is_not_duplicated_and_gains_the_chats_readers(store):
    w = World()
    w.own[OWN] = "Weekly sync"
    own = M.parsed(asyncio.run(w.call(M.READ_TOOL, {"meeting_ids": [OWN]})))[0]
    assert M.upsert(store, own, NOW) == "new"
    assert not _can_read(store, OWN, CHAT_A)             # his own, unshared: his alone
    _say(store, CHAT_A, f"Sam Owner: https://notes.granola.ai/d/{OWN}")
    counts = _run(store, w, NOW + 60)
    assert counts["same"] == 1 and counts["new"] == 0 and M.count(store) == 1
    assert w.fetches == []                              # the connection read it; the page was never opened
    assert _can_read(store, OWN, CHAT_A) and not _can_read(store, OWN, CHAT_B)


def test_an_unreadable_link_is_recorded_and_retried_with_nothing_sent(store, monkeypatch):
    w = World()
    w.pages[DOC] = SIGN_IN_PAGE
    submit = AsyncMock()
    monkeypatch.setattr(feeds, "submit", submit)
    manager = AsyncMock()
    _say(store, CHAT_A, f"Dana Vale: {SHARE}")
    counts = _run(store, w, NOW, manager)
    row = S.link_row(store, S.links_in(SHARE)[0])
    assert counts["unread"] == 1 and row["status"] == "unread" and row["tries"] == 1
    assert "signing in" in row["reason"] and row["next_try"] > NOW
    assert M.count(store) == 0
    assert _run(store, w, NOW + 1, manager)["unread"] == 0          # not yet due
    later = NOW
    for _ in range(S.MAX_TRIES - 1):
        later = S.link_row(store, row["link"])["next_try"] + 1
        _run(store, w, later, manager)
    row = S.link_row(store, row["link"])
    assert row["status"] == "gave_up" and row["tries"] == S.MAX_TRIES
    assert _run(store, w, later + 10 * S.RETRY_MAX_S, manager) == {k: 0 for k in _run(store, w, later, manager)}
    # the page shows the note again later: a fresh share reads it
    submit.assert_not_called()
    assert not manager.mock_calls


def test_an_excluded_chats_link_is_ignored(store, monkeypatch):
    got = S.notice_stored(store, 1, CHAT_A, "inbound", "telegram", f"Dana: {SHARE}",
                          {"chat": "Clinic patient desk", "speaker": "Dana"})
    assert got == [] and S.link_row(store, S.links_in(SHARE)[0]) is None

    class Reader:
        async def search(self, query, since, limit):
            return [{"chat": -1009, "kind": "group", "title": "Patient intake", "id": 5, "at": NOW,
                     "sender_name": "Dana", "out": False, "text": SHARE},
                    {"chat": 4242, "kind": "bot", "title": "Some bot", "id": 6, "at": NOW,
                     "sender_name": "Bot", "out": False, "text": SHARE},
                    {"chat": -1010, "kind": "channel", "title": "News", "id": 7, "at": NOW,
                     "sender_name": "", "out": False, "text": SHARE}]

    assert asyncio.run(S.account_look(store, Reader(), NOW)) == 0
    assert S.link_row(store, S.links_in(SHARE)[0]) is None


def test_a_changed_note_is_refreshed(store):
    w = World()
    w.pages[DOC] = _page(DOC, summary="First version.")
    _say(store, CHAT_A, f"Dana Vale: {SHARE}")
    assert _run(store, w)["new"] == 1
    assert _run(store, w, NOW + 60)["same"] == 0                     # not due for a refresh yet
    w.pages[DOC] = _page(DOC, summary="Second version, with the owner on the action items.", version=9)
    counts = _run(store, w, NOW + S.REFRESH_S + 1)
    assert counts["changed"] == 1 and M.count(store) == 1
    assert "Second version" in E.get(store, f"n-{DOC}")["text"]
    assert "First version" not in E.get(store, f"n-{DOC}")["text"]


def test_the_backfill_stores_and_sends_nothing_then_a_live_share_raises_one_event(store, monkeypatch):
    w = World()
    w.pages[DOC] = _page(DOC)
    w.pages[OTHER] = _page(OTHER, title="Vendor call")
    submit = AsyncMock(return_value=1)
    monkeypatch.setattr(feeds, "submit", submit)
    manager = AsyncMock()
    with store._lock:                                   # a message stored before this code ran
        store._db.execute("INSERT INTO messages(chat_id,kind,mode,text,created_at) VALUES(?,?,?,?,?)",
                          (CHAT_A, "inbound", "telegram", f"Dana Vale: {SHARE}", NOW - 5 * 86400))
        store._db.commit()

    class Reader:
        async def search(self, query, since, limit):
            assert since == NOW - S.BACKFILL_S
            return [{"chat": 801, "kind": "dm", "title": "Eli Stone", "id": 12, "at": NOW - 86400,
                     "sender_name": "Eli Stone", "out": False, "text": f"https://notes.granola.ai/d/{OTHER}"}]

    assert S.backfill_stored(store, NOW) == 1
    assert asyncio.run(S.account_look(store, Reader(), NOW)) == 1
    counts = _run(store, w, NOW, manager)
    assert counts["new"] == 2 and counts["events"] == 0 and M.count(store) == 2
    submit.assert_not_called()
    assert not manager.mock_calls
    # the account share is read like that chat's transcripts: the other person's one-to-one chat with the owner
    brainaccess.ledger_access_path().write_text(json.dumps({"access": {}}), encoding="utf-8")
    brainaccess.clear_cache()
    assert brainaccess.note_readable(f"granola-{OTHER}", {brainaccess.member_key("801")}, graphmem.group_for)
    assert not brainaccess.note_readable(f"granola-{OTHER}", {brainaccess.member_key("802")}, graphmem.group_for)
    # after the backfill, a live share of a new call raises the meetings feed's own event, once
    third = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"
    w.pages[third] = _page(third, title="Board prep")
    _say(store, CHAT_B, f"Eli Stone: https://notes.granola.ai/d/{third}")
    counts = _run(store, w, NOW + 120, manager)
    assert counts["events"] == 1
    (mgr, source, items), kw = submit.call_args
    assert source == M.SOURCE and items[0]["key"] == f"{M.SOURCE}:{third}" and items[0]["episode"] == f"n-{third}"
    assert items[0]["shared"]["chat"] == CHAT_B and items[0]["shared"]["sender"] == "Eli Stone"


def test_links_are_found_in_the_shapes_people_send():
    text = (f"see {SHARE}?utm_source=granola-app, and https://notes.granola.ai/d/{OWN}. "
            "not https://granola.ai/pricing")
    assert S.links_in(text) == [SHARE, f"https://notes.granola.ai/d/{OWN}"]


RATE_LIMIT = ("Rate limit reached for this account (shared by all its sessions). Wait at least 253 seconds before "
              "retrying this tool.\n{\"error\":{\"code\":\"rate_limit\",\"reason\":\"exhausted\",\"retryable\":true,"
              "\"retry_after_seconds\":253}}")


class Limited(World):
    """The notes connection on a free plan that has used its calls: every read is the rate-limit answer."""

    async def call(self, tool, args):
        self.calls.append((tool, dict(args)))
        return RATE_LIMIT


def test_a_rate_limited_notes_connection_never_stops_a_shared_page_being_read(store):
    # Live 2026-12-15: every link failed "the read failed (RuntimeError)": the connection was asked first, answered
    # with its rate limit, and that answer was taken for a broken read, so the readable shared page was never opened.
    w = Limited()
    w.pages[DOC] = _page(DOC)
    w.pages[OTHER] = _page(OTHER, title="Vendor call")
    _say(store, CHAT_A, f"Dana Vale: {SHARE} and https://notes.granola.ai/d/{OTHER}")
    counts = _run(store, w)
    assert counts["new"] == 2 and counts["unread"] == 0 and M.count(store) == 2
    assert w.calls == []


def test_a_rate_limit_waits_its_time_without_spending_a_try_or_asking_again(store, caplog):
    w = Limited()
    w.pages[DOC] = SIGN_IN_PAGE                 # the page shows no note, so the connection is the only route
    w.pages[OTHER] = SIGN_IN_PAGE
    _say(store, CHAT_A, f"Dana Vale: {SHARE}")
    _say(store, CHAT_B, f"Eli Stone: https://notes.granola.ai/d/{OTHER}")
    with caplog.at_level("INFO", logger=S.logger.name):
        _run(store, w)
    assert len(w.calls) == 1                    # the second link waits for the connection instead of asking again
    for link in (S.links_in(SHARE)[0], f"https://notes.granola.ai/d/{OTHER}"):
        row = S.link_row(store, link)
        assert row["status"] == "unread" and row["tries"] == 0 and "rate limited" in row["reason"]
        assert row["next_try"] >= NOW + 250
    assert "RateLimited via page+granola" in caplog.text and "RateLimited via page" in caplog.text


def test_a_failed_read_logs_its_exception_and_route(store, caplog):
    w = World()

    async def broken(url):
        raise ConnectionResetError("reset")

    _say(store, CHAT_A, f"Dana Vale: https://notes.granola.ai/d/{DOC}")
    with caplog.at_level("INFO", logger=S.logger.name):
        asyncio.run(S.process(store, NOW, call=w.call, fetch=broken))
    row = S.link_row(store, f"https://notes.granola.ai/d/{DOC}")
    assert row["reason"] == "the read failed (ConnectionResetError via page)"
    assert "ConnectionResetError via page" in caplog.text


def test_his_own_note_shown_on_a_shared_page_is_his_one_episode(store):
    w = Limited()
    own = {"note_id": OWN, "title": "Pilot review", "held_at": M._epoch("2025-12-01T15:30:00Z"), "ends_at": None,
           "attendees": ["Sam Owner"], "summary": "Own summary", "private_notes": "", "context": "",
           "url": f"https://notes.granola.ai/d/{OWN}", "remote_updated": "x", "transcript": None}
    M.upsert(store, own, NOW)
    w.pages[DOC] = _page(DOC, title="Pilot review")
    _say(store, CHAT_A, f"Dana Vale: {SHARE}")
    counts = _run(store, w)
    assert counts["same"] == 1 and counts["new"] == 0 and M.count(store) == 1
    assert _can_read(store, OWN, CHAT_A) and not _can_read(store, OWN, CHAT_B)


def test_links_failed_by_the_rate_limit_misread_are_read_on_the_next_pass(store):
    w = World()
    w.pages[DOC] = _page(DOC)
    _say(store, CHAT_A, f"Dana Vale: {SHARE}")
    with store._lock:
        store._db.execute("UPDATE shared_note_links SET status='unread', tries=2, next_try=?, "
                          "reason='the read failed (RuntimeError)'", (NOW + 86400,))
        store._db.commit()
    with store._lock:                           # as live: the first release never recorded the reset
        store._db.execute("DELETE FROM meeting_notes_state WHERE key='shared_misread_reset'")
        store._db.commit()
    store._shared_notes_ready = False           # the next release starts
    assert _run(store, w)["new"] == 1
    store._shared_notes_ready = False
    with store._lock:                           # once only: a later failure is not reset again
        store._db.execute("UPDATE shared_note_links SET status='unread', next_try=?, reason='the read failed (RuntimeError)'",
                          (NOW + 86400,))
        store._db.commit()
    S.ensure(store)
    assert S.link_row(store, S.links_in(SHARE)[0])["status"] == "unread"

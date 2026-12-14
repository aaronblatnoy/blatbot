"""The read audit of long-term memory (gate/brainreads.py): every recall records which facts it returned, to
which chat and for which request, ids only; the console shows who each fact was shown to and when. Every
name, id and address here is invented; the search is stubbed."""

from __future__ import annotations

import json
import sqlite3

import pytest

from inkbox_claude.gate import brainreaders, brainreads, graphmem
from test_brain_readers import OLIVE, world  # noqa: F401  (the shared made-up world)


@pytest.fixture
def audit(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_READS_DB", str(tmp_path / "reads.db"))
    return tmp_path / "reads.db"


def _uuid(facts, text):
    return next(f["uuid"] for f in facts if f["fact"] == text)


def test_a_recall_records_the_chat_and_the_fact_ids(world, audit):
    store, people, facts = world
    groups = graphmem.readable_groups(store, f"tg:{OLIVE}", is_approver=False, is_group=False, handles=[f"telegram:{OLIVE}"])
    got = graphmem.search("tea", f"tg:{OLIVE}", False, max_facts=50, groups=groups)
    fid = _uuid(facts, "olive's own chat")
    assert fid in {f["uuid"] for f in got}
    reads = brainreads.reads_of(fid)
    assert reads[0]["chat"] == f"tg:{OLIVE}" and reads[0]["owner"] is False and reads[0]["source"] == "recall"
    assert brainreads.shown([fid]) == {fid: 1}
    # The owner's own recall is recorded as his.
    graphmem.search("tea", "owner", True, max_facts=50, groups=None)
    assert brainreads.reads_of(fid)[0]["owner"] is True and brainreads.shown([fid]) == {fid: 2}


def test_ids_only_never_the_words_or_the_query(world, audit):
    store, people, facts = world
    graphmem.search("a very particular question about tea", "owner", True, max_facts=50, groups=None)
    raw = audit.read_bytes()
    assert b"particular question" not in raw
    assert not any(f["fact"].encode() in raw for f in facts)
    db = sqlite3.connect(str(audit))
    cols = {r[1] for r in db.execute("PRAGMA table_info(reads)")} | {r[1] for r in db.execute("PRAGMA table_info(read_facts)")}
    assert cols == {"id", "at", "chat", "owner", "request", "source", "facts", "read_id", "fact"}


def test_a_runs_search_carries_its_request_and_view_as_is_nobodys_read(world, audit):
    store, people, facts = world
    fid = _uuid(facts, "olive's own chat")
    with brainreads.reading("tool", 4242):
        graphmem.search("tea", "", True, max_facts=50, groups=None)
    assert brainreads.reads_of(fid)[0]["request"] == 4242 and brainreads.reads_of(fid)[0]["source"] == "tool"
    before = brainreads.shown([fid])
    brainreaders.view_as(store, "person", people["Olive"], "tea")
    brainreaders.view_as(store, "owner", "", "tea")
    assert brainreads.shown([fid]) == before


def test_a_broken_audit_never_takes_a_recall_down(world, audit):
    store, people, facts = world
    audit.write_bytes(b"not a database")
    assert len(graphmem.search("tea", "owner", True, max_facts=50, groups=None)) == len(facts)


def test_the_console_shows_who_a_fact_was_shown_to_without_chat_keys(world, audit, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from inkbox_claude.console import access, routes
    store, people, facts = world
    fid = _uuid(facts, "said in the book club")
    graphmem.search("club", "tg:-950", False, max_facts=50, groups=[graphmem.group_for("tg:-950")])
    monkeypatch.setattr(access, "is_tailnet_peer", lambda r: True)

    async def go():
        app = web.Application()
        routes.register(app, SimpleNamespace(sessions=SimpleNamespace(store=store), cfg=SimpleNamespace()))
        async with TestClient(TestServer(app)) as c:
            got = await (await c.get(f"/console/api/memory/reads?fact={fid}")).json()
            assert got["reads"][0]["who"] == "Book club" and got["reads"][0]["group"] is True
            assert "tg:-950" not in json.dumps(got)
            seen = await (await c.get("/console/api/memory/viewas?kind=chat&id=" + got["reads"][0]["chat"] + "&q=club")).json()
            assert seen["facts"][0]["shown"] == 1
    asyncio.run(go())


def test_a_meaning_search_from_the_console_is_nobodys_read(world, audit):
    from inkbox_claude.console import brain
    store, people, facts = world
    brain.episodes(store, {"q": "club", "meaning": "1"})
    assert brainreads.shown([f["uuid"] for f in facts]) == {}

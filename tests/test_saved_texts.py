"""Texts Robin asked to keep word for word: stored byte for byte, given to the memory graph as the episode text-<id>,
come back byte for byte, reach his private turns (and nobody else's unless shared with their role), and are kept by a
run tool that is his alone. Read back through memory_episodes (tests/test_kept_text_episode.py)."""

from __future__ import annotations

import asyncio
import io
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import graphmem, hosttools, jevagent, savedtexts
from inkbox_claude.gate import scopes as sc
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from inkbox_claude.gate.store import Store
from test_gate import FakePicker, approver_meta, make_manager, stranger_meta
from tests.quiet import until_quiet

REPO = Path(__file__).resolve().parents[1]

NOTE = ("Hi Sam,\n\n"
        'I\'m a fellow Lakeside alum -- "Consulting Group" at HVC \U0001F44B\n'
        "\tIndented line, then trailing spaces   \n"
        "Windows line\r\n"
        "Best,\nRobin   \n\n")
TITLE = "LinkedIn connection note for Lakeside alumni"
ASK = "what was the linkedin note i send to lakeside alumni"


def fresh(tmp_path):
    return Store(str(tmp_path / "gate.db"))


# -- storage -------------------------------------------------------------------------------------


def test_saved_text_comes_back_byte_identical(tmp_path):
    s = fresh(tmp_path)
    row = s.save_text(TITLE, NOTE)
    got = s.get_text(row["id"])
    assert got["text"] == NOTE and got["text"].encode() == NOTE.encode()
    assert got["title"] == TITLE and got["retired_at"] is None
    # A fresh connection to the same file reads the same bytes: it is the database, not a cache.
    assert fresh(tmp_path).get_text(row["id"])["text"] == NOTE
    assert [t["text"] for t in s.list_texts()] == [NOTE]


def test_text_is_never_clipped_or_reformatted(tmp_path):
    s = fresh(tmp_path)
    long_text = "word " * 5000 + "\n  end  "
    row = s.save_text("long one", long_text)
    assert s.get_text(row["id"])["text"] == long_text


def test_same_title_replaces_and_retires_the_old_one(tmp_path):
    s = fresh(tmp_path)
    first = s.save_text("My bio", "old bio", now=100.0)
    second = s.save_text("  my   BIO ", "new bio", now=200.0)   # same title: spacing and case aside
    assert second["id"] != first["id"] and second["replaced_id"] == first["id"]
    assert [t["text"] for t in s.list_texts()] == ["new bio"]
    old = s.get_text(first["id"])
    assert old["text"] == "old bio" and old["retired_at"] == 200.0          # kept, not deleted
    assert [t["id"] for t in s.list_texts(include_retired=True)] == [second["id"], first["id"]]
    again = s.save_text("My bio", "new bio")                                   # same text again: nothing new
    assert again["unchanged"] and again["id"] == second["id"] and len(s.list_texts(include_retired=True)) == 2


def test_search_ranks_a_title_match_first_and_ignores_case(tmp_path):
    s = fresh(tmp_path)
    in_body = s.save_text("Email signature", "Robin\nLakeside Co-President, LinkedIn: /in/x", now=100.0)
    in_title = s.save_text("LinkedIn connection note", "Hi, I would like to connect.", now=50.0)
    unrelated = s.save_text("Wifi", "password hunter2", now=300.0)
    got = [t["id"] for t in s.search_texts("LINKEDIN")]
    assert got == [in_title["id"], in_body["id"]] and unrelated["id"] not in got
    assert s.search_texts("the a of") == []                                    # only stopwords
    s.retire_text(in_title["id"])
    assert [t["id"] for t in s.search_texts("linkedin")] == [in_body["id"]]


SQLITE_ONLY = pytest.mark.skipif(os.environ.get("STORE_BACKEND") == "postgres",
                                 reason="opens a sqlite file directly; the Postgres equivalents are below")


@SQLITE_ONLY
def test_table_is_created_on_an_existing_database(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    Store(str(path))                                    # an older database
    con = sqlite3.connect(path)
    con.execute("DROP TABLE saved_texts")
    con.commit()
    con.close()
    s = Store(str(path))                                # reopened: the table is made, nothing else touched
    assert s.save_text("t", "x")["id"] >= 1 and s.saved_texts_available


# -- the module: the graph is given the episode, never failing the save ---------------------------


def test_the_graph_is_given_the_episode_title_first_then_the_exact_words(tmp_path, monkeypatch):
    posted = []
    monkeypatch.setattr(graphmem, "write_now", lambda payload: posted.append(payload) or True)
    s = fresh(tmp_path)
    row = savedtexts.save(s, TITLE, NOTE)
    assert row["graph"] is True and len(posted) == 1
    msg = posted[0]["messages"][0]
    assert msg["name"] == f"text-{row['id']}" and msg["role_type"] == "user"
    assert msg["content"] == f"{TITLE}\n{NOTE}"                                  # the words, byte for byte
    from datetime import datetime
    assert datetime.fromisoformat(msg["timestamp"]).timestamp() == pytest.approx(row["created_at"])
    assert posted[0]["group_id"] == graphmem.SHARED_GROUP
    assert s.get_text(row["id"])["graph_at"] is not None                        # the graph has it now


def test_a_failing_graph_write_does_not_fail_the_save(tmp_path, monkeypatch):
    s = fresh(tmp_path)

    def boom(payload):
        raise RuntimeError("graph is down")
    monkeypatch.setattr(graphmem, "write_now", boom)
    row = savedtexts.save(s, TITLE, NOTE)
    assert row["graph"] is False and s.get_text(row["id"])["text"] == NOTE
    monkeypatch.setattr(graphmem, "write_now", lambda payload: False)          # refused: same
    assert savedtexts.save(s, "other", "text")["graph"] is False
    assert len(s.list_texts()) == 2


def test_an_unchanged_save_does_not_tell_the_graph_again(tmp_path, monkeypatch):
    posted = []
    monkeypatch.setattr(graphmem, "write_now", lambda payload: posted.append(payload) or True)
    s = fresh(tmp_path)
    savedtexts.save(s, "t", "x")
    savedtexts.save(s, "t", "x")
    assert len(posted) == 1


def test_a_change_is_a_new_episode_given_to_the_graph(tmp_path, monkeypatch):
    posted = []
    monkeypatch.setattr(graphmem, "write_now", lambda payload: posted.append(payload) or True)
    s = fresh(tmp_path)
    first = savedtexts.save(s, "My bio", "old bio")
    second = savedtexts.save(s, "my bio", "new bio")
    assert [p["messages"][0]["name"] for p in posted] == [f"text-{first['id']}", f"text-{second['id']}"]
    assert posted[1]["messages"][0]["content"] == "my bio\nnew bio"


def test_an_unchanged_save_the_graph_never_took_is_given_again(tmp_path, monkeypatch):
    s = fresh(tmp_path)
    monkeypatch.setattr(graphmem, "write_now", lambda payload: False)            # the graph is not taking writes
    savedtexts.save(s, "t", "x")
    posted = []
    monkeypatch.setattr(graphmem, "write_now", lambda payload: posted.append(payload) or True)
    savedtexts.save(s, "t", "x")
    assert len(posted) == 1 and s.texts_not_in_graph() == []


def test_graph_sync_writes_every_live_text_the_graph_lacks_once(tmp_path, monkeypatch):
    s = fresh(tmp_path)
    monkeypatch.setattr(graphmem, "write_now", lambda payload: False)
    a = savedtexts.save(s, "Alpha", "alpha words", note_graph=False)
    b = savedtexts.save(s, "Bravo", "bravo words")                              # refused at save time
    old = s.save_text("Charlie", "first wording", now=10.0)
    s.save_text("charlie", "second wording", now=20.0)                          # the first is retired: never synced
    posted = []
    post = lambda payload: posted.append(payload["messages"][0]["name"]) or True  # noqa: E731
    assert savedtexts.graph_sync(s, post) == {"written": 3, "left": 0}
    live = {r["id"] for r in s.list_texts()}
    assert set(posted) == {f"text-{i}" for i in live} and f"text-{old['id']}" not in posted
    assert {a["id"], b["id"]} <= live
    assert savedtexts.graph_sync(s, post) == {"written": 0, "left": 0} and len(posted) == 3   # idempotent
    # A refusal stops the run and leaves the rest for next time.
    s.save_text("Delta", "delta words")
    assert savedtexts.graph_sync(s, lambda payload: False) == {"written": 0, "left": 1}
    out = io.StringIO()
    assert savedtexts.main(["graph-sync"], store=s, out=out, post=post) == 0 and out.getvalue() == "written 1, left 0\n"
    assert savedtexts.main(["graph-sync"], store=s, out=io.StringIO(), post=post) == 0 and len(posted) == 4


def test_the_graph_copy_masks_a_pasted_key_as_the_message_path_does_and_the_table_keeps_it(tmp_path):
    s = fresh(tmp_path)
    key = "secret_TESTONLYkeptkeyvalue1234"
    row = s.save_text("Door panel", f"Panel key: {key}\nPassword: plum-lantern-7")
    content = savedtexts.graph_payload(row)["messages"][0]["content"]
    assert key not in content and "Password: plum-lantern-7" in content
    assert s.get_text(row["id"])["text"].endswith("plum-lantern-7") and key in s.get_text(row["id"])["text"]


# -- recall: the owner's private turns only ------------------------------------------------------


def owner_turn(tmp_path, meta, picker=True):
    """Run one owner message that asks for the saved note and creates a run; returns (manager, router call)."""
    m, sent = make_manager(tmp_path)
    m.store.save_text(TITLE, NOTE)
    if picker:
        m.task_picker = FakePicker(choice="new")
    m.router.next = RouterOutput(reply="On it.", task="new", task_title="Send the note",
                                 request=RouterRequest(prompt="PARAPHRASE", scopes=["calendar"], summary="note"))

    async def go():
        await m.get("robin").handle_inbound(ASK, "imessage", meta)
        await until_quiet()
    asyncio.run(go())
    return m


def test_owner_private_turn_gets_the_exact_text_in_router_input_and_run_prompt(tmp_path):
    m = owner_turn(tmp_path, approver_meta())
    routed = " ".join(str(c.get("task_memory") or "") for c in m.router.calls)
    assert savedtexts.HEADER in routed and NOTE in routed
    prompt = m.store.get_request(1).prompt
    assert savedtexts.HEADER in prompt and NOTE in prompt           # byte for byte, trailing spaces included


def test_a_follow_up_that_does_not_name_the_text_still_gets_it(tmp_path):
    """2026-12-12: a request to send a saved message to someone, then a follow-up asking what that text
    was. The second message names nothing; the first is matched along with it."""
    follow_up = "what was the text that i sent him. it's in your memory."
    m = owner_turn(tmp_path, approver_meta())
    session = m.get("robin")
    block = session.saved_texts_block(follow_up)
    assert savedtexts.HEADER in block and NOTE in block
    # With nothing earlier in the chat that names it, the same words alone match nothing.
    m2, _ = make_manager(tmp_path / "other")
    m2.store.save_text(TITLE, NOTE)
    fresh_session = m2.get("robin")
    fresh_session.mode, fresh_session.reply_meta = "imessage", approver_meta()
    assert fresh_session.reads_all_tasks() and fresh_session.saved_texts_block(follow_up) == ""


def test_a_group_turn_with_the_owner_speaking_gets_none(tmp_path):
    meta = dict(approver_meta(), group_title="Friends", conversation_kind="group")
    m = owner_turn(tmp_path, meta)
    session = m.get("robin")
    assert session.is_approver() and session.in_group() and not session.reads_all_tasks()
    assert session.saved_texts_block(ASK) == ""
    everything = " ".join(str(c.get("task_memory") or "") for c in m.router.calls)
    everything += " ".join(r.prompt for r in [m.store.get_request(1)] if r)
    assert NOTE not in everything and savedtexts.HEADER not in everything and "Lakeside alum" not in everything


def test_a_strangers_direct_chat_gets_none(tmp_path):
    m, sent = make_manager(tmp_path)
    m.store.save_text(TITLE, NOTE)
    m.task_picker = FakePicker(choice="new")
    m.router.next = RouterOutput(reply="Sure.", task="new", task_title="note",
                                 request=RouterRequest(prompt="P", scopes=["calendar"], summary="s"))
    asyncio.run(m.get("c1").handle_inbound(ASK, "email", stranger_meta()))
    session = m.get("c1")
    assert not session.reads_all_tasks() and session.saved_texts_block(ASK) == ""
    everything = " ".join(str(c.get("task_memory") or "") for c in m.router.calls)
    everything += " ".join(r.prompt for r in m.store.pending())
    assert NOTE not in everything and savedtexts.HEADER not in everything
    assert all(NOTE not in str(x[1]) for x in sent)


def test_no_match_adds_no_block(tmp_path):
    s = fresh(tmp_path)
    s.save_text(TITLE, NOTE)
    assert savedtexts.recall_block(s, "what is on my calendar tomorrow") == ""
    assert savedtexts.recall_block(s, "") == ""


def test_the_bound_names_a_text_too_long_to_fit_by_title_and_never_clips_it(tmp_path):
    s = fresh(tmp_path)
    big = "linkedin " + "x" * (savedtexts.MAX_CHARS + 500)
    big_row = s.save_text("LinkedIn long bio", big, now=300.0)
    small = s.save_text("LinkedIn short bio", "Short bio here.", now=200.0)
    block = savedtexts.recall_block(s, "linkedin bio")
    assert "Short bio here." in block
    assert big not in block and big[:200] not in block                         # not even a clipped piece
    assert f'[t-{big_row["id"]}] "LinkedIn long bio"' in block and "Too long to show" in block
    assert "memory_episodes" in block and f"[t-{small['id']}]" in block


def test_at_most_three_texts_and_four_thousand_characters_per_turn(tmp_path):
    s = fresh(tmp_path)
    for i in range(5):
        s.save_text(f"Pitch version {i}", f"pitch {i} " + "y" * 100, now=100.0 + i)
    block = savedtexts.recall_block(s, "pitch version")
    assert block.count("<<<") == 3 and block.count(">>>") == 3
    assert block.count("[t-") == 5                                                # the other two are named
    s2 = Store(str(tmp_path / "second.db"))
    for i in range(3):
        s2.save_text(f"Template {i}", f"<{i}>" + "t" * 1800, now=10.0 + i)                    # 3 x 1800 > 4000
    block2 = savedtexts.recall_block(s2, "template")
    assert block2.count("<<<") == 2 and "Too long to show" in block2
    assert sum(len(t["text"]) for t in s2.list_texts() if t["text"] in block2) <= savedtexts.MAX_CHARS


# -- tools: Robin's own requests only ------------------------------------------------------------


def test_the_save_tool_is_robins_and_refuses_everyone_else(tmp_path, monkeypatch):
    monkeypatch.setattr(graphmem, "write_now", lambda payload: False)
    s = fresh(tmp_path)
    saved = savedtexts.tool_save({"title": TITLE, "text": NOTE}, s, True)
    row = s.list_texts()[0]
    assert saved.startswith("Saved word for word") and row["text"] == NOTE and f"t-{row['id']}" in saved
    again = savedtexts.tool_save({"title": TITLE, "text": NOTE + "!"}, s, True)
    assert "kept retired" in again and len(s.list_texts()) == 1
    assert savedtexts.tool_save({"title": "x", "text": "y"}, s, False).startswith("ERROR")
    assert len(s.list_texts()) == 1
    assert savedtexts.tool_save({"title": "", "text": "y"}, s, True).startswith("ERROR")


def test_the_save_tool_is_registered_owner_only_and_gated_in_both_engines(tmp_path, monkeypatch):
    monkeypatch.setattr(graphmem, "write_now", lambda payload: False)
    assert sc.registry_problems() == []
    assert "saved_texts_write" in sc.OWNER_ONLY_SCOPES
    assert "mcp__host__saved_text_save" in sc.tools_for(["saved_texts_write"])
    assert set(savedtexts.TOOLS) <= set(sc.owner_gated_tools())
    assert set(savedtexts.TOOLS) <= set(jevagent.VIRTUAL_TOOLS)
    assert jevagent.is_write_tool("mcp__host__saved_text_save")
    assert not jevagent.is_destructive("mcp__host__saved_text_save", {})
    s = fresh(tmp_path)
    manager = SimpleNamespace(store=s)
    other = jevagent.ToolBox(None, {}, manager=manager, is_commander=False, request=SimpleNamespace(id=None))
    with pytest.raises(RuntimeError, match="belongs to Robin"):
        asyncio.run(other.call("mcp__host__saved_text_save", {"title": "t2", "text": "x"}))
    mine = jevagent.ToolBox(None, {}, manager=manager, is_commander=True, request=SimpleNamespace(id=None))
    assert "Saved word for word" in asyncio.run(mine.call("mcp__host__saved_text_save", {"title": "t2", "text": "x"}))
    server = hosttools.sdk_server(manager=manager, is_commander=True, owner_asked=True)
    assert server is not None


def test_memory_tools_tell_runs_where_an_exact_wording_lives():
    for text in (hosttools.MEMORY_SEARCH_DESCRIPTION, sc.TOOL_PURPOSE["mcp__host__memory_search"]):
        assert "memory_episodes" in text and "unchanged" in text and "saved_text_save" in text
        assert "saved_text_find" not in text
    assert "t-" in hosttools.MEMORY_EPISODES_SCHEMA["properties"]["episode"]["description"]


# -- command line --------------------------------------------------------------------------------


def test_command_line_add_then_show_round_trips_stdin_text(tmp_path, monkeypatch):
    monkeypatch.setattr(graphmem, "write_now", lambda payload: False)
    s = fresh(tmp_path)
    out = io.StringIO()
    stdin = io.TextIOWrapper(io.BytesIO(NOTE.encode()), encoding="utf-8", newline="")
    assert savedtexts.main(["add", "--title", TITLE], store=s, stdin=stdin, out=out) == 0
    new_id = int(out.getvalue().strip())
    shown = io.BytesIO()
    shown_out = io.TextIOWrapper(shown, encoding="utf-8", newline="")
    assert savedtexts.main(["show", str(new_id)], store=s, out=shown_out) == 0
    assert shown.getvalue() == NOTE.encode()
    listing = io.StringIO()
    savedtexts.main(["list"], store=s, out=listing)
    assert listing.getvalue().startswith(f"{new_id}\t{TITLE}\t")


@SQLITE_ONLY
def test_command_line_opens_the_gateways_own_database_from_the_environment(tmp_path):
    db = tmp_path / "gate.db"
    env = dict(os.environ, GATE_DB_PATH=str(db), PYTHONPATH=str(REPO), GRAPHITI_URL="")
    env.pop("PYTEST_CURRENT_TEST", None)
    run = lambda *a, **kw: subprocess.run([sys.executable, "-m", "inkbox_claude.gate.savedtexts", *a],
                                          env=env, cwd=tmp_path, capture_output=True, timeout=120, **kw)
    added = run("add", "--title", TITLE, input=NOTE.encode())
    assert added.returncode == 0, added.stderr
    text_id = int(added.stdout.decode().strip())
    shown = run("show", str(text_id))
    assert shown.returncode == 0 and shown.stdout == NOTE.encode()      # \r\n, trailing spaces, emoji, all of it
    assert Store(str(db)).get_text(text_id)["text"] == NOTE             # the same file the gateway would open
    assert run("show", "999").returncode == 1


# -- Postgres (runs only when BLATBOT_TEST_PG_DSN points at a throwaway database) ----------------

PG_DSN = os.environ.get("BLATBOT_TEST_PG_DSN", "")
needs_pg = pytest.mark.skipif(not PG_DSN, reason="set BLATBOT_TEST_PG_DSN to a throwaway Postgres database")


def _pg_schema_dsn(schema):
    import psycopg
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        conn.execute(f'CREATE SCHEMA "{schema}"')
    sep = "&" if "?" in PG_DSN else "?"
    return f"{PG_DSN}{sep}options=-c%20search_path%3D{schema}"


def _real_store(dsn):
    cls = Store.__mro__[1] if Store.__name__ == "_PgRoutedStore" else Store   # the suite may route Store to a schema
    return cls(dsn)


@needs_pg
def test_postgres_table_is_created_on_an_existing_database_and_round_trips(tmp_path):
    import psycopg
    dsn = _pg_schema_dsn("saved_texts_existing")
    _real_store(dsn)                                              # an existing gate database
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("DROP TABLE saved_texts")                    # one from before this table existed
    s = _real_store(dsn)                                          # reopened: made again, nothing else touched
    assert s.saved_texts_available
    first = s.save_text("My bio", "old \u2028 bio\r\n", now=100.0)
    second = s.save_text("my bio", NOTE, now=200.0)
    assert s.get_text(second["id"])["text"] == NOTE and s.get_text(first["id"])["retired_at"] == 200.0
    assert [t["id"] for t in s.list_texts()] == [second["id"]]
    assert [t["id"] for t in s.search_texts("BIO")] == [second["id"]]
    assert savedtexts.recall_block(s, "what is my bio").count(NOTE) == 1
    assert s.retire_text(second["id"]) and s.list_texts() == []


@needs_pg
def test_postgres_command_line_round_trips_through_the_gateways_environment(tmp_path):
    dsn = _pg_schema_dsn("saved_texts_cli")
    env = dict(os.environ, GATE_DB_PATH=dsn, PYTHONPATH=os.pathsep.join([str(REPO), os.environ.get("PYTHONPATH", "")]),
               GRAPHITI_URL="")
    env.pop("PYTEST_CURRENT_TEST", None)
    run = lambda *a, **kw: subprocess.run([sys.executable, "-m", "inkbox_claude.gate.savedtexts", *a],
                                          env=env, cwd=tmp_path, capture_output=True, timeout=120, **kw)
    added = run("add", "--title", TITLE, input=NOTE.encode())
    assert added.returncode == 0, added.stderr
    shown = run("show", added.stdout.decode().strip())
    assert shown.returncode == 0 and shown.stdout == NOTE.encode()
    assert _real_store(dsn).list_texts()[0]["title"] == TITLE

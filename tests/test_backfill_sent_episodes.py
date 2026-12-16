"""The back-fill of what was sent before the brain kept it (scripts/backfill_sent_episodes.py): a dry run that touches nothing
and counts by kind and month, and an apply that adds and never changes or removes. Invented chats, words and files."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from inkbox_claude import filestore
from inkbox_claude.gate import episodes as E, graphmem
from inkbox_claude.gate.store import Store

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "backfill_sent_episodes.py"
spec = importlib.util.spec_from_file_location("backfill_sent_episodes", SCRIPT)
bf = importlib.util.module_from_spec(spec)
sys.modules["backfill_sent_episodes"] = bf
spec.loader.exec_module(bf)

bf.GRAPH_WAIT_S = 0.0

NOV = 1_763_000_000.0      # 2025-11
DEC = 1_765_000_000.0      # 2025-12


@pytest.fixture
def old(tmp_path, monkeypatch):
    monkeypatch.setenv("FILE_STORE_DIR", str(tmp_path / "files"))
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.delenv("GRAPHITI_URL", raising=False)
    db = str(tmp_path / "gate.db")
    store = Store(db)
    store.set_thread("owner", "idle", "telegram", {"owner": 1, "sender": "telegram:1"})
    store.set_thread("tg:-77", "idle", "telegram", {"conversation_kind": "group", "group_title": "Club"})
    pic = tmp_path / ("c" * 32 + ".png")
    pic.write_bytes(b"\x89PNG invented")

    def sent(chat, text, at, *, kind="reply", mode="telegram", meta=None, line=True, role="answer"):
        rid = store.add_outbox(chat, chat, mode, text, meta or {}, kind)
        store.set_outbox_state(rid, "sent", provider_message_id="tg:1:5")
        mid = None
        with store._lock:
            store._db.execute("UPDATE outbox SET created_at=?, sent_at=? WHERE id=?", (at, at, rid))
            store._db.commit()
        if line:
            mid = store.add_message(chat, "outbound", text, mode, role=role)
            with store._lock:
                store._db.execute("UPDATE messages SET created_at=? WHERE id=?", (at + 1, mid))
                store._db.commit()
        return rid, mid
    rows = {
        "reply": sent("owner", "All done.", NOV),
        "card": sent("owner", "Send the note to Dana\n\n#4 yes / no", NOV + 10, kind="approval", meta={"ask_request_id": 4},
                     role="notice"),
        "media": sent("owner", "The page.", DEC, meta={"generated_images": [str(pic)]}, line=False),
        "group": sent("tg:-77", "Menu attached.", DEC + 5, meta={"group_title": "Club"}),
        "gone": sent("owner", "Missing file.", DEC + 9, meta={"generated_files": [str(tmp_path / "nothing.pdf")]}, line=False),
    }
    lone = store.add_message("owner", "outbound", "Needs your yes (#7)", "telegram", role="notice")
    ack = store.add_message("owner", "outbound", "On it.", "telegram", role="ack")
    with store._lock:
        store._db.execute("UPDATE messages SET created_at=? WHERE id IN (?,?)", (NOV + 20, lone, ack))
        store._db.commit()
    store._db.close()
    yield {"db": db, "rows": rows, "lone": lone, "ack": ack, "tmp": tmp_path, "pic": pic}


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_a_dry_run_counts_by_kind_and_month_and_touches_nothing(old, capsys):
    before = digest(old["db"])
    assert bf.main(["--db", old["db"], "--no-graph", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert digest(old["db"]) == before                                   # the database file is byte for byte the same
    assert not (old["tmp"] / "files").exists()                           # no file kept, no index written
    assert "reply" in out and "card" in out and "file" in out and "other" in out
    assert "would be kept (copied once, tied to its episode)" in out and "gone from disk: cannot be kept" in out
    assert "a line with no Outbox row, a card's words" in out
    assert "2025-11" in out and "2025-12" in out
    import sqlite3
    db = sqlite3.connect(old["db"])
    assert db.execute("SELECT COUNT(*) FROM sent_episodes").fetchone()[0] == 0     # the table is the store's, never written to


def test_the_plan_counts_exactly(old):
    r = bf.Reader(old["db"])
    data = bf.read_all(r, 0)
    got = bf.plan(data["outbox"], data["messages"], data["threads"], None, items=data["items"])
    assert dict(got["rows"]) == {"reply": 1, "card": 1, "file": 2, "other": 1}
    assert got["by_month"]["2025-11"] == {"reply": 1, "card": 1, "legacy line": 1}
    assert dict(got["files"]) == {"would be kept (copied once, tied to its episode)": 1, "gone from disk: cannot be kept": 1}
    assert dict(got["legacy"]) == {"a line with no Outbox row, a card's words": 1}
    # With the graph read: the lines it holds need nothing.
    ids = {old["rows"]["reply"][1], old["rows"]["group"][1]}
    seen = bf.plan(data["outbox"], data["messages"], data["threads"], ids, items=data["items"])
    assert seen["actions"]["reply"]["line is in the graph already: nothing to add"] == 1
    assert seen["actions"]["card"]["line exists, not in the graph: put it in"] == 1
    assert seen["actions"]["file"]["write the line and put it in the graph"] == 2


def test_apply_adds_what_is_missing_and_a_second_run_adds_nothing(old, monkeypatch, capsys):
    assert bf.main(["--db", old["db"], "--apply"]) == 0
    first = capsys.readouterr().out
    assert "kept 5 sent things" in first and "1 lines that had no Outbox row" in first and "0 errors" in first
    store = Store(old["db"])
    media = store.sent_get(old["rows"]["media"][0])
    ep = E.get(store, E.msg_ref(media["message_id"]))
    assert ep["text"] == "The page." and len(E.files_of(ep)) == 1
    card = store.sent_get(old["rows"]["card"][0])
    assert card["message_id"] == old["rows"]["card"][1] and card["kind"] == "card"       # the existing line, not a copy
    assert E.msg_ref(card["message_id"]) in [e["id"] for e in E.find(store, limit=50)["episodes"]]
    lone = store.sent_get(-old["lone"])
    assert lone["kind"] == "card" and store.sent_for_message(old["lone"]) is not None
    assert store.sent_for_message(old["ack"]) is None                                    # a progress ack stays out
    n_lines = store._db.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"]
    n_files = len(filestore.load_index())
    store._db.close()
    assert bf.main(["--db", old["db"], "--apply"]) == 0
    assert "kept 0 sent things and 0 lines" in capsys.readouterr().out
    store = Store(old["db"])
    assert store._db.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"] == n_lines
    assert len(filestore.load_index()) == n_files
    # Nothing that existed was changed: the picture and the first lines are as they were.
    assert old["pic"].read_bytes() == b"\x89PNG invented"
    assert store._db.execute("SELECT text FROM messages WHERE id=?", (old["rows"]["card"][1],)).fetchone()["text"].endswith("#4 yes / no")

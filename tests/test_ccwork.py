"""Changing a file a Claude session made, from Robin's bare words, and sending him the result (ccwork.py,
workround.py). Synthetic transcripts and files in a temporary home only: nothing here reads a real session,
reaches a Mac or sends anything."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from inkbox_claude.gate import ccsend, ccwork, outcomes, workround


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / ".claude" / "projects").mkdir(parents=True)
    (h / ".claude" / "sessions").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.delenv("CCSESSIONS_CLAUDE_DIR", raising=False)
    monkeypatch.setenv("CCSESSIONS_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CCWORK_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    monkeypatch.setattr(ccwork.shutil, "which", lambda name: None)   # no Spotlight in tests
    return h


def iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + ".000Z"


def transcript(home: Path, sid: str, cwd: str, entries: list, entry: str = "cli", title: str = "") -> Path:
    d = home / ".claude" / "projects" / cwd.replace("/", "-")
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{sid}.jsonl"
    lines = []
    if title:
        lines.append(json.dumps({"type": "ai-title", "aiTitle": title}))
    for at, typ, content in entries:
        lines.append(json.dumps({"type": typ, "timestamp": iso(at), "cwd": cwd, "entrypoint": entry,
                                 "message": {"role": typ, "content": content}}))
    p.write_text("\n".join(lines) + "\n")
    return p


def sid(n: int) -> str:
    return f"{n:08d}-0000-4000-8000-000000000000"


def write_call(path: str) -> list:
    return [{"type": "tool_use", "id": "t1", "name": "Write", "input": {"file_path": path, "content": "x"}}]


def bash_call(cmd: str) -> list:
    return [{"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": cmd}}]


def test_outputs_finds_written_and_built_files_and_refuses_patient_folders(home):
    now = time.time()
    proj = home / "hvc" / "opmg"
    proj.mkdir(parents=True)
    (proj / "OPMG Deliverable 7.pptx").write_bytes(b"pk")
    (proj / "build_deck.py").write_text("x")
    (proj / "notes.md").write_text("x")
    transcript(home, sid(1), str(proj), [
        (now - 100, "user", "make the deck"),
        (now - 90, "assistant", bash_call('python build_deck.py --out "OPMG Deliverable 7.pptx"')),
        (now - 80, "assistant", write_call(str(proj / "notes.md"))),
        (now - 70, "assistant", [{"type": "text", "text": "Saved the deck."}]),
    ], title="OPMG strategic action deck")
    phi = home / "riverton-derm-billing"
    phi.mkdir()
    (phi / "claims.pptx").write_bytes(b"pk")
    transcript(home, sid(2), str(phi), [(now - 50, "assistant", write_call(str(phi / "claims.pptx")))])
    auto = home / "auto"
    auto.mkdir()
    (auto / "bot.pptx").write_bytes(b"pk")
    transcript(home, sid(3), str(auto), [(now - 40, "assistant", write_call(str(auto / "bot.pptx")))], entry="sdk-py")
    res = ccwork.op_outputs({"days": 2})
    names = {r["name"]: r for r in res["files"]}
    assert set(names) == {"OPMG Deliverable 7.pptx", "notes.md"}
    assert names["OPMG Deliverable 7.pptx"]["session_id"] == sid(1)
    assert names["OPMG Deliverable 7.pptx"]["session_title"] == "OPMG strategic action deck"
    assert names["notes.md"]["how"] == "wrote"
    assert res["held_sessions"] == 1


def _row(name, mtime, **kw):
    return {"name": name, "show": f"~/work/{name}", "path": f"/h/work/{name}", "ext": Path(name).suffix.lower(),
            "mtime": mtime, "touched_at": mtime, "session_title": kw.get("title", ""), "session_cwd": kw.get("cwd", ""),
            "machine": "Mac", "session_id": sid(9), "live": False, "messaging": False, "size": 1, "how": "wrote"}


def test_choose_bare_words_named_words_versions_and_ties():
    now = time.time()
    rows = [_row("opmg-deck.pptx", now - 600, cwd="/h/hvc/opmg"), _row("lakeside-pitch.pptx", now - 7200),
            _row("memo.docx", now - 60), _row("notes.md", now - 30)]
    # "the deck" alone: the deck he was just working on, clearly the latest.
    assert ccwork.choose(rows, "tighten slide 4 on the deck", now)["pick"]["name"] == "opmg-deck.pptx"
    assert ccwork.choose(rows, "make the lakeside deck punchier", now)["pick"]["name"] == "lakeside-pitch.pptx"
    assert ccwork.choose(rows, "shorten the memo", now)["pick"]["name"] == "memo.docx"
    # Two decks touched within the hour and no words to tell them apart: ask.
    close = rows + [_row("other.pptx", now - 900)]
    assert len(ccwork.choose(close, "tighten slide 4 on the deck", now)["choices"]) == 3
    # Versions of one deck resolve to the newest.
    versions = [_row("pitch.pptx", now - 5000), _row("pitch-v2.pptx", now - 100)]
    assert ccwork.choose(versions, "make the pitch deck punchier", now)["pick"]["name"] == "pitch-v2.pptx"
    assert "none" in ccwork.choose(rows, "fix the zebra deck", now)


def test_slides_named():
    assert ccwork.slides_named("tighten slide 4") == [4]
    assert ccwork.slides_named("merge slides 2 and 3") == [2, 3]
    assert ccwork.slides_named("make it punchier") == []


def test_turns_reads_the_answer_after_the_passed_message_masks_and_withholds(home):
    now = time.time()
    proj = home / "decks"
    proj.mkdir()
    deck = proj / "pitch.pptx"
    deck.write_bytes(b"pk")
    old = now - 3600
    os.utime(proj, (old, old))
    marker = ccsend.PREFIX
    transcript(home, sid(4), str(proj), [
        (now - 500, "assistant", [{"type": "text", "text": "old answer"}]),
        (now - 30, "user", f"<cross-session-message>{marker}\n\ntighten slide 4</cross-session-message>"),
        (now - 20, "assistant", bash_call("python edit.py pitch.pptx")),
        (now - 10, "assistant", [{"type": "text", "text": "Slide 4 is tighter. token=abcdef123456\n\nThe patient chart notes are attached."}]),
    ])
    t = ccwork.op_turns({"session_id": sid(4), "since": now - 60, "marker": marker[:40]})
    assert t["ok"] and t["asked"] and t["state"] == "ended"
    assert "old answer" not in t["answer"]
    assert "Slide 4 is tighter." in t["answer"] and "abcdef123456" not in t["answer"]
    assert "[withheld: may concern patient data]" in t["answer"] and "chart notes" not in t["answer"]
    assert [f["name"] for f in t["files"]] == ["pitch.pptx"]
    phi = home / "patient-intake"
    phi.mkdir()
    transcript(home, sid(5), str(phi), [(now - 5, "assistant", [{"type": "text", "text": "x"}])])
    assert not ccwork.op_turns({"session_id": sid(5), "since": now - 60})["ok"]


def test_turns_counts_a_cross_session_message_recorded_as_a_meta_turn(home):
    now = time.time()
    proj = home / "decks"
    proj.mkdir()
    marker = ccsend.PREFIX
    p = transcript(home, sid(11), str(proj), [
        (now - 500, "assistant", [{"type": "text", "text": "made the deck"}]),
        (now - 10, "assistant", [{"type": "text", "text": "Slide 2 is punchier now."}]),
    ])
    meta = {"type": "user", "isMeta": True, "timestamp": iso(now - 30), "cwd": str(proj),
            "message": {"role": "user", "content": "Another Claude session sent a message:\n<cross-session-message from=\"uds:/x\">"
                        f"{marker}\n\nmake slide 2 punchier</cross-session-message>"}}
    lines = p.read_text().splitlines()
    lines.insert(1, json.dumps(meta))
    p.write_text("\n".join(lines) + "\n")
    t = ccwork.op_turns({"session_id": sid(11), "since": now - 60, "marker": marker[:40]})
    assert t["asked"] and t["answer"] == "Slide 2 is punchier now."
    assert t["turns"][0]["role"] == "user" and "make slide 2 punchier" in t["turns"][0]["text"]


def test_done_needs_the_message_taken_an_answer_and_one_quiet_poll():
    idle = {"ok": True, "state": "idle", "asked": True, "answer": "done"}
    assert not ccwork.done(idle, 0) and ccwork.done(idle, 1)
    assert not ccwork.done({**idle, "asked": False}, 3)        # still its own earlier work
    assert not ccwork.done({**idle, "state": "working"}, 3)
    assert ccwork.done({"ok": True, "state": "ended", "answer": ""}, 1)


def test_fetch_returns_bytes_and_refuses_secrets_and_library(home):
    (home / "Desktop").mkdir()
    f = home / "Desktop" / "deck.pptx"
    f.write_bytes(b"\x00\x01binary")
    res = ccwork.op_fetch({"path": "~/Desktop/deck.pptx"})
    assert res["ok"] and base64.b64decode(res["data"]) == b"\x00\x01binary"
    assert res["sha256"] == hashlib.sha256(b"\x00\x01binary").hexdigest()
    (home / "Library").mkdir()
    (home / "Library" / "x.pdf").write_bytes(b"x")
    assert not ccwork.op_fetch({"path": "~/Library/x.pdf"})["ok"]
    (home / "Desktop" / "billing-claims.pdf").write_bytes(b"x")
    assert not ccwork.op_fetch({"path": "~/Desktop/billing-claims.pdf"})["ok"]
    assert not ccwork.op_fetch({"path": "/etc/hosts"})["ok"]


def test_resume_refuses_open_sessions_and_patient_folders(home, monkeypatch):
    proj = home / "decks"
    proj.mkdir()
    assert not ccwork.op_resume({"session_id": sid(6), "message": "x", "cwd": str(home / "patient-files")})["ok"]
    monkeypatch.setattr(ccwork.ccsessions, "_registry", lambda: {sid(6): {"pid": 1}})
    assert "is open" in ccwork.op_resume({"session_id": sid(6), "message": "x", "cwd": str(proj)})["reason"]


def test_resume_runs_claude_detached_with_the_sessions_own_mode(home, monkeypatch, tmp_path):
    proj = home / "decks"
    proj.mkdir()
    seen = {}

    class P:
        pid = 424242

        def wait(self):
            return 0

    def popen(cmd, **kw):
        seen["cmd"], seen["cwd"], seen["env"] = cmd, kw["cwd"], kw["env"]
        return P()
    monkeypatch.setattr(ccwork.subprocess, "Popen", popen)
    monkeypatch.setattr(ccsend, "_claude_bin", lambda: "/bin/claude")
    monkeypatch.setattr(ccsend, "_permission_mode", lambda s: "acceptEdits")
    res = ccwork.op_resume({"session_id": sid(7), "message": "tighten slide 4", "cwd": str(proj)})
    assert res["ok"]
    assert seen["cmd"][:3] == ["/bin/claude", "-p", "tighten slide 4"]
    assert "--resume" in seen["cmd"] and sid(7) in seen["cmd"] and "acceptEdits" in seen["cmd"]
    assert seen["cwd"] == str(proj) and seen["env"]["JEV_NO_DISPATCH"] == "1"
    assert json.loads((tmp_path / "jobs" / f"{sid(7)}.json").read_text())["pid"] == 424242


def test_a_finished_headless_job_is_done_even_if_its_process_lingers(home, monkeypatch, tmp_path):
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    (jobs / f"{sid(12)}.json").write_text(json.dumps({"pid": os.getpid()}))   # a pid that answers kill(pid, 0)
    (jobs / f"{sid(12)}.out").write_text('{"type":"system"}\n')
    assert ccwork._job_alive(sid(12))
    (jobs / f"{sid(12)}.out").write_text('{"type":"system"}\n{"type":"result","result":"done"}\n')
    assert not ccwork._job_alive(sid(12))


def _fake_link(monkeypatch, turns_seq, deck_bytes=b"newdeck"):
    calls = []
    seq = list(turns_seq)

    def call(machine, op, args, wait_s=90):
        calls.append((machine, op))
        if op == "turns":
            return seq.pop(0) if len(seq) > 1 else seq[0]
        if op == "fetch":
            return {"ok": True, "name": "pitch.pptx", "data": base64.b64encode(deck_bytes).decode(),
                    "sha256": hashlib.sha256(deck_bytes).hexdigest(),
                    "previews": [{"name": "pitch slide 4.png", "data": base64.b64encode(b"png").decode()}]}
        raise AssertionError(op)
    monkeypatch.setattr(ccwork, "call", call)
    return calls


def test_watch_waits_for_the_answer_then_captures_the_delivery_in_dry_run(home, monkeypatch):
    working = {"ok": True, "state": "working", "asked": True, "answer": "", "files": []}
    finished = {"ok": True, "state": "idle", "asked": True, "answer": "Tightened slide 4 to three bullets.",
                "files": [{"path": "/h/decks/pitch.pptx", "show": "~/decks/pitch.pptx", "name": "pitch.pptx",
                           "ext": ".pptx", "mtime": time.time(), "how": "made"}]}
    calls = _fake_link(monkeypatch, [working, finished, finished])
    watch = {"key": "1:x", "request_id": 1, "machine": "Mac", "session_id": sid(8), "since": time.time() - 5,
             "deadline": time.time() + 60, "file": {"path": "/h/decks/pitch.pptx", "show": "~/decks/pitch.pptx",
                                                    "name": "pitch.pptx", "ext": ".pptx"},
             "instruction": "tighten slide 4", "then": "", "slides": [4], "dry_run": True, "how": "passed in"}
    ccwork.save_watch(watch["key"], watch)
    asyncio.run(workround._watch(None, watch, poll_s=0))
    assert [op for _, op in calls] == ["turns", "turns", "turns", "fetch"]
    lines = (ccwork.state_dir() / "deliveries.jsonl").read_text().splitlines()
    got = json.loads(lines[-1])
    assert got["text"].startswith("pitch.pptx is updated.") and "three bullets" in got["text"]
    assert [f["name"] for f in got["files"]] == ["pitch.pptx", "pitch slide 4.png"]
    assert ccwork.load_watches() == {}


def test_watch_gives_up_after_the_limit_and_says_so(home, monkeypatch):
    _fake_link(monkeypatch, [{"ok": True, "state": "working", "asked": True, "answer": "Halfway.", "files": []}])
    watch = {"key": "2:x", "request_id": 2, "machine": "Mac", "session_id": sid(8), "since": time.time(),
             "deadline": time.time() - 1, "file": {"path": "/h/a.pptx", "show": "~/a.pptx", "name": "a.pptx", "ext": ".pptx"},
             "instruction": "x", "then": "", "slides": [], "dry_run": True}
    asyncio.run(workround._watch(None, watch, poll_s=0))
    got = json.loads((ccwork.state_dir() / "deliveries.jsonl").read_text().splitlines()[-1])
    assert "has not finished after an hour" in got["text"] and got["files"] == []


def test_tool_refuses_anyone_but_robin_and_asks_when_ambiguous(home, monkeypatch):
    assert asyncio.run(workround.change_mac_work({"instruction": "x"}, False)) == workround.REFUSAL
    now = time.time()
    rows = [_row("a.pptx", now - 100), _row("b.pptx", now - 200)]
    monkeypatch.setattr(ccwork, "candidates", lambda days=14: (rows, []))
    out = asyncio.run(workround.change_mac_work({"instruction": "tighten slide 4 on the deck"}, True))
    assert "ask_owner" in out and "~/work/a.pptx" in out and "~/work/b.pptx" in out


def test_tool_passes_in_and_starts_a_watch(home, monkeypatch):
    now = time.time()
    monkeypatch.setattr(ccwork, "candidates", lambda days=14: ([_row("opmg.pptx", now - 100)], []))
    monkeypatch.setattr(ccwork, "pass_in", lambda row, text: {"ok": True, "reason": "", "session_id": sid(9),
                                                              "how": "resumed", "since": now})
    started = []
    monkeypatch.setattr(workround, "start_watch", lambda m, w: started.append(w))
    out = asyncio.run(workround.change_mac_work({"instruction": "make the opmg deck punchier"}, True))
    assert out.startswith("Underway on ~/work/opmg.pptx: I continued the session that made it")
    assert started[0]["session_id"] == sid(9) and started[0]["instruction"] == "make the opmg deck punchier"
    assert ccwork.load_watches()[started[0]["key"]]["machine"] == "Mac"


def test_message_carries_robins_words_and_only_which_file():
    msg = ccwork.message_for("tighten slide 4 on the deck", _row("opmg.pptx", 0))
    assert msg.startswith(ccsend.PREFIX) and "tighten slide 4 on the deck" in msg
    assert msg.endswith("(The file he means: ~/work/opmg.pptx)")


def test_send_message_attaches_only_files_this_round_trip_fetched(home, tmp_path):
    inside = ccwork.state_dir() / "5" / "x" / "deck.pptx"
    inside.parent.mkdir(parents=True)
    inside.write_bytes(b"x")
    assert workround.allowed_files([str(inside)]) == [str(inside.resolve())]
    outside = tmp_path / "secret.pptx"
    outside.write_bytes(b"x")
    with pytest.raises(ValueError):
        workround.allowed_files([str(outside)])
    assert "files" in outcomes.SEND_MESSAGE_SCHEMA["properties"]


def test_off_for_sidekick(monkeypatch):
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "0")
    assert not workround.enabled()
    monkeypatch.setenv("CLAUDE_SESSIONS_ENABLED", "1")
    monkeypatch.setenv("MAC_WORK_ENABLED", "0")
    assert not workround.enabled()

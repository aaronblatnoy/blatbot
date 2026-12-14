"""Claude ledger: Claude Code sessions on the owner's Mac become durable facts in the brain."""

import json
import re
import time

from inkbox_claude.gate import claudeledger as cl

SID = "11111111-2222-3333-4444-555555555555"


def _rec(kind, text=None, ts="2026-01-05T15:00:00Z", **extra):
    if kind == "user":
        msg = {"role": "user", "content": text}
    elif kind == "result":
        kind, msg = "user", {"role": "user", "content": [{"type": "tool_result", "content": text}]}
    elif kind == "tool":
        kind, msg = "assistant", {"role": "assistant", "content": [{"type": "tool_use", "name": text[0], "input": text[1]}]}
    else:
        msg = {"role": "assistant", "content": [{"type": "text", "text": text}]}
    return {"type": kind, "message": msg, "timestamp": ts, "cwd": "/home/user/project", "entrypoint": "cli", **extra}


def _write(tmp_path, records, sid=SID, project="-home-sam"):
    d = tmp_path / project
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{sid}.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in records))
    return p


def _conf(skip=(r"acmeclinic",), drop=()):
    return {"skip": cl._rx(cl.SKIP_GENERIC + list(skip)), "drop": cl._rx(cl.PHI_GENERIC + list(drop)), "owner": "Sam"}


def _collect(tmp_path, records, conf=None, now=None, **kw):
    _write(tmp_path, records, **kw)
    state = {}
    eps = cl.collect(state, conf or _conf(), root=tmp_path, now=now or time.time() + 3600)
    return state, eps


NOW_TS = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 7200))


def test_keeps_asks_and_final_replies_only(tmp_path):
    _, eps = _collect(tmp_path, [
        _rec("user", "plan the offsite for the club", ts=NOW_TS),
        _rec("assistant", "Let me look.", ts=NOW_TS),
        _rec("tool", ("Bash", {"command": "ls"}), ts=NOW_TS),
        _rec("result", "file1 file2", ts=NOW_TS),
        _rec("assistant", "The offsite is set for March 3 at Acme Hall.", ts=NOW_TS),
    ])
    assert len(eps) == 1
    turn = eps[0]["turns"][0]
    assert turn["ask"] == "plan the offsite for the club"
    assert turn["reply"] == "The offsite is set for March 3 at Acme Hall."
    assert "file1" not in json.dumps(eps)
    assert re.fullmatch(r"claude-" + SID + r"-1-5", eps[0]["name"])


def test_session_touching_a_skipped_system_is_never_read(tmp_path):
    state, eps = _collect(tmp_path, [
        _rec("user", "check the schedule", ts=NOW_TS),
        _rec("tool", ("mcp__acmeclinic__lookup", {"q": "x"}), ts=NOW_TS),
        _rec("assistant", "Done.", ts=NOW_TS),
    ])
    assert eps == []
    assert all(f["skip"] for f in state["files"].values())


def test_agent_brief_naming_a_system_does_not_skip_but_the_turn_is_dropped(tmp_path):
    _, eps = _collect(tmp_path, [
        _rec("user", "rename the club board roles", ts=NOW_TS),
        _rec("assistant", "Renamed APM to PM.", ts=NOW_TS),
        _rec("user", "never send patient data anywhere", ts=NOW_TS),
        _rec("tool", ("Agent", {"prompt": "skip acmeclinic sessions"}), ts=NOW_TS),
        _rec("assistant", "Understood.", ts=NOW_TS),
    ])
    text = json.dumps(eps)
    assert "Renamed APM to PM." in text
    assert "patient" not in text


def test_secrets_are_masked(tmp_path):
    _, eps = _collect(tmp_path, [
        _rec("user", "the password is Tr0ub4dor99 and key sk-abcdefghijklmnopqrstuvwx", ts=NOW_TS),
        _rec("assistant", "Saved.", ts=NOW_TS),
    ])
    text = json.dumps(eps)
    assert "Tr0ub4dor99" not in text and "sk-abcdefghij" not in text


def test_headless_runs_and_temp_folders_are_skipped(tmp_path):
    _, eps = _collect(tmp_path, [_rec("user", "hello there", ts=NOW_TS, entrypoint="sdk-cli"),
                                 _rec("assistant", "Hi.", ts=NOW_TS)])
    assert eps == []
    _, eps = _collect(tmp_path, [_rec("user", "hello there", ts=NOW_TS), _rec("assistant", "Hi.", ts=NOW_TS)],
                      project="-private-tmp-x", sid="99999999-2222-3333-4444-555555555555")
    assert all(not e["session"].startswith("9999") for e in eps)


def test_backfill_reaches_back_seven_days_only(tmp_path):
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 10 * 86400))
    _, eps = _collect(tmp_path, [_rec("user", "old ask", ts=old), _rec("assistant", "old reply", ts=old),
                                 _rec("user", "new ask", ts=NOW_TS), _rec("assistant", "new reply", ts=NOW_TS)])
    text = json.dumps(eps)
    assert "new ask" in text and "old ask" not in text


def test_advance_moves_only_past_what_was_written(tmp_path):
    state, eps = _collect(tmp_path, [_rec("user", "first ask", ts=NOW_TS), _rec("assistant", "first reply", ts=NOW_TS)])
    key = eps[0]["_file"]
    cl.advance(state, eps, [])
    assert state["files"][key]["offset"] == 0
    cl.advance(state, eps, [eps[0]["name"]])
    assert state["files"][key]["offset"] > 0
    again = cl.collect(state, _conf(), root=tmp_path, now=time.time() + 3600)
    assert again == []


def test_ingest_writes_only_facts_jev_passes():
    ep = {"name": f"claude-{SID}-1-9", "session": SID, "day": "2026-01-05", "project": "~/club", "at": 1767625200,
          "turns": [{"hm": "10:00", "ask": "who is treasurer", "reply": "Dana Lee is the treasurer."}]}
    posted = []
    res = cl.ingest([json.dumps(ep)], post=lambda p: posted.append(p) or True,
                    extract_fn=lambda tr, e, o: [{"kind": "person", "fact": "Dana Lee is the club treasurer."},
                                                 {"kind": "outcome", "fact": "Sam ran ls in a folder."}],
                    judge_fn=lambda facts, e, o: [0.9, 0.1], owner="Sam", phi=None, group="g", label="access owner")
    assert res["written"] == [ep["name"]] and res["facts"] == 2 and res["kept"] == 1
    body = posted[0]["messages"][0]["content"]
    assert "Dana Lee is the club treasurer." in body and "ran ls" not in body
    assert posted[0]["messages"][0]["source_description"].endswith("access owner")


def test_ingest_writes_nothing_when_nothing_is_durable():
    ep = {"name": f"claude-{SID}-1-9", "day": "2026-01-05", "turns": [{"hm": "10:00", "ask": "hi", "reply": "hello"}]}
    res = cl.ingest([json.dumps(ep)], post=lambda p: (_ for _ in ()).throw(AssertionError("no write")),
                    extract_fn=lambda tr, e, o: [], judge_fn=lambda f, e, o: [], owner="Sam", group="g", label="l")
    assert res["written"] == [] and res["skipped"] == [ep["name"]]


def test_ingest_stops_at_a_failure_so_the_rest_retry_in_order():
    eps = [{"name": f"claude-{SID}-{i}-{i}", "day": "2026-01-05", "turns": [{"hm": "10:00", "ask": "a", "reply": "b"}]}
           for i in (1, 2)]

    def boom(*a):
        raise OSError("model down")
    res = cl.ingest([json.dumps(e) for e in eps], post=lambda p: True, extract_fn=boom,
                    judge_fn=lambda f, e, o: [], owner="Sam", group="g", label="l")
    assert res["failed"] == [eps[0]["name"]] and res["written"] == []


def test_ingest_refuses_other_names():
    res = cl.ingest([json.dumps({"name": "msg-12", "turns": [{"ask": "a", "reply": "b"}]})],
                    post=lambda p: True, extract_fn=lambda *a: [{"kind": "outcome", "fact": "x" * 20}],
                    judge_fn=lambda f, e, o: [1.0], owner="Sam", group="g", label="l")
    assert res["written"] == [] and res["skipped"] == []


def test_most_recent_session_goes_first(tmp_path):
    older = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3 * 86400))
    _write(tmp_path, [_rec("user", "older ask", ts=older), _rec("assistant", "older reply", ts=older)],
           sid="aaaaaaaa-2222-3333-4444-555555555555")
    _write(tmp_path, [_rec("user", "newer ask", ts=NOW_TS), _rec("assistant", "newer reply", ts=NOW_TS)])
    eps = cl.collect({}, _conf(), root=tmp_path, now=time.time() + 3600, limit=1)
    assert len(eps) == 1 and eps[0]["session"] == SID

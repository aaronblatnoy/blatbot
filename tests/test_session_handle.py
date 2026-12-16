"""The run can read the session a proof came from, by its opaque id; nothing it writes carries the id or the name."""
from __future__ import annotations

import asyncio

from inkbox_claude.gate import ccsend, proofreview, workround
from test_proof_review import OWNER, env, say, send_plain, the_item, _quick  # noqa: F401

SESSION = {"session": "zeta-build-ledger", "session_id": "sess_9x-kappa.7", "host": "hostzulu"}


def test_the_context_line_has_the_id_as_a_tool_handle_and_never_the_name(env):
    send_plain(env, **{"from": SESSION})
    item = the_item(env)
    lines = proofreview.context_lines(env.m.store, item["id"], full=True)
    sent_by = next(line for line in lines if line.startswith("sent by:"))
    assert "claude_session_read (session: sess_9x-kappa.7)" in sent_by
    assert "for the tool only and is never written to him" in sent_by
    text = " ".join(lines)
    assert SESSION["session"] not in text and SESSION["host"] not in text


def test_the_short_context_line_carries_no_handle(env):
    send_plain(env, **{"from": SESSION})
    lines = proofreview.context_lines(env.m.store, the_item(env)["id"], full=False)
    assert SESSION["session_id"] not in " ".join(lines)


def test_what_he_is_told_never_has_the_id_or_the_name(env):
    send_plain(env, **{"from": SESSION})
    token = the_item(env)["id"]
    kept = proofreview.kept_line(env.m.store, token)
    told = asyncio.run(proofreview.keep_comment(env.m, token, "the legend is missing"))
    for text in (kept, told):
        for secret in (SESSION["session"], SESSION["session_id"], SESSION["host"]):
            assert secret not in text


def test_the_read_tool_resolves_a_session_by_its_id(monkeypatch):
    row = {"machine": "Mac", "s": {"id": SESSION["session_id"], "name": "other words", "title": "", "latest_ask": "",
                                   "project": "", "cwd": "", "first_ask": ""}}
    other = {"machine": "Mac", "s": {"id": "sess_other", "name": "x", "title": "", "latest_ask": "", "project": "",
                                     "cwd": "", "first_ask": ""}}
    monkeypatch.setattr(ccsend, "_pool", lambda now: [other, row])
    assert workround._resolve_any(SESSION["session_id"], "all") == {"row": row}
    assert workround._resolve_any("OTHER WORDS", "all") == {"row": row}        # names still work

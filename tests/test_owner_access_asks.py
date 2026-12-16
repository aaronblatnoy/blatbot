"""Access asks and the owner (2026-12-05): he was never offered the approval, was asked for access on
his own request, and got an ask and a held group post that explained nothing.

A. Robin's own request never asks Robin for access: what he can hold is granted at once and
   the same request carries on.
B. An access ask about someone else's request ends with one plain yes-or-no question, and his
   yes in his own thread, in any words, resumes that original request where it was asked.
C. An answer to the chat the work was asked in is never held for his yes.
D. Blatbot can read his Brightpath code, read-only, always fetched fresh.
No network.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import time

from inkbox_claude.gate import hosttools, wording
from inkbox_claude.gate.scopes import (SCOPE_TREE_ALWAYS, SCOPE_TREE_SYSTEMS, EXPLICIT_ONLY_SCOPES,
                                       SCOPES, tools_for)

from test_ask_poll import make_manager, provider_id_of, robin

OWNER_TG = "6755550195"
GROUP = "tg:-5275550107"
IDS = re.compile(r"#\d+|\bT\d+\b|request \d+")


def group_manager(tmp_path):
    m, sent = make_manager(tmp_path)
    m.approver_telegram_id = OWNER_TG
    m.store.set_thread(GROUP, "idle", mode="telegram",
                       meta={"conversation_kind": "group", "group_title": "Lantern Crew Chat",
                             "telegram_chat_id": "-5275550107"})
    return m, sent


def group_request(m, *, sender=f"telegram:{OWNER_TG}", name="Robin Vale", scopes=(), state="running",
                  prompt="read my frontend for brightpath and find the actual underlying problem"):
    return m.store.create_request(
        chat_id=GROUP, sender=sender, sender_name=name, mode="telegram", subject="",
        original_message="@xy_blatbot " + prompt, summary=prompt, scopes=list(scopes), prompt=prompt,
        state=state, task_id=m.store.create_task(prompt)["id"])


def to_robin(sent):
    return [t for (target, t, _mode, _meta) in sent if "imessage" in str(target) or target.startswith("tg:" + OWNER_TG)]


# -- A: the owner is never asked about his own request ------------------------------------


def test_owners_group_request_gets_his_sessions_at_once_and_nothing_is_sent_to_him(tmp_path):
    async def scenario():
        m, sent = group_manager(tmp_path)
        assert "claude_sessions_read" in EXPLICIT_ONLY_SCOPES
        req = group_request(m)
        assert m._asked_by_owner(req) and not m._is_owner_request(req)
        status = {"access_request": {"scopes": ["claude_sessions_read"], "why": "To see the session."},
                  "access_ask_count": 1, "session_id": "s-727", "ok": False}
        prompt = await m.handle_access_ask(req, status)
        assert prompt and prompt.startswith("Access granted"), prompt
        fresh = m.store.get_request(req.id)
        assert "claude_sessions_read" in fresh.scopes
        assert fresh.state == "running" and not (fresh.status or {}).get("access_request")
        assert sent == [], "nothing goes to anyone: not an ask, not a wait notice"
    asyncio.run(scenario())


def test_owners_deferred_access_call_resumes_the_same_request_in_the_same_chat(tmp_path):
    async def scenario():
        m, sent = group_manager(tmp_path)
        req = group_request(m)
        resumed = []

        async def execute(r, **kw):
            resumed.append((r.id, r.chat_id, kw))
        m.execute = execute
        status = {"deferred": {"id": "toolu_1", "name": "mcp__host__request_access",
                               "input": {"access": ["claude_sessions_read"], "why": "x"}, "kind": "access",
                               "session_id": "s-727"},
                  "access_request": {"scopes": ["claude_sessions_read"], "why": "x"},
                  "outcome": "deferred", "ok": False}
        await m.deliver_late_result(req, status)
        await asyncio.sleep(0)
        assert resumed and resumed[0][0] == req.id and resumed[0][1] == GROUP
        assert resumed[0][2] == {"continuation": "continue", "resume_session": "s-727"}
        assert len(m.store.pending()) == 0 and sent == []
        assert m.store.get_request(req.id).status["deferred_decision"] == {"id": "toolu_1", "allow": True}
    asyncio.run(scenario())


def test_owners_notes_in_a_group_are_refused_to_the_run_not_asked_of_him(tmp_path):
    async def scenario():
        m, sent = group_manager(tmp_path)
        req = group_request(m)
        status = {"access_request": {"scopes": ["vault_read"], "why": "His notes."}, "access_ask_count": 1}
        prompt = await m.handle_access_ask(req, status)
        assert prompt and "Not available in this chat" in prompt
        fresh = m.store.get_request(req.id)
        assert "vault_read" not in fresh.scopes and "vault_read" in fresh.status["access_refused"]
        assert fresh.state == "running" and sent == []
    asyncio.run(scenario())


def test_owners_own_request_access_tool_grants_explicit_only_scopes(tmp_path):
    m, sent = group_manager(tmp_path)
    req = group_request(m, scopes=["web"])
    reply = hosttools.request_access({"access": ["claude_sessions_read"], "why": "To see the session."}, m, req)
    assert reply.startswith("Access granted"), reply
    assert "claude_sessions_read" in m.store.get_request(req.id).scopes and sent == []


def test_someone_elses_request_in_the_same_group_still_asks(tmp_path):
    async def scenario():
        m, sent = group_manager(tmp_path)
        req = group_request(m, sender="telegram:4242", name="Sam Lee")
        assert not m._asked_by_owner(req)
        status = {"access_request": {"scopes": ["claude_sessions_read"], "why": "To see the session."}}
        assert await m.handle_access_ask(req, status) is None
        assert m.store.get_request(req.id).state == "pending"
        assert any("Access for Sam Lee" in t for t in to_robin(sent))
    asyncio.run(scenario())


def test_the_owners_session_reader_is_open_to_his_own_ask_anywhere():
    from inkbox_claude.gate import ccsessions
    if not ccsessions.enabled():
        return
    out = asyncio.run(hosttools.claude_sessions({}, False))
    assert out == hosttools.CLAUDE_SESSIONS_REFUSAL


# -- B: an ask ends in a question; his yes resumes the original ---------------------------


def test_an_access_ask_ends_with_a_plain_yes_or_no_question_and_no_ids(tmp_path):
    async def scenario():
        m, sent = make_manager(tmp_path)
        req = m.store.create_request(chat_id="imessage:dana", sender="+15595550100", sender_name="Dana Whitfield",
                                     mode="imessage", subject="", original_message="any follow ups?",
                                     summary="any follow ups?", scopes=["web"], prompt="p", state="running",
                                     task_id=m.store.create_task("follow ups")["id"])
        status = {"access_request": {"scopes": ["calendar"], "why": "To see the meeting times."}}
        assert await m.handle_access_ask(req, status) is None
        ask = [t for t in to_robin(sent) if "Dana Whitfield" in t][-1]
        question = ask.rstrip()
        assert not re.search(r"(?m)^#\d+ yes", ask)
        last = question.splitlines()[0]
        # The title names whose access it is; what it would reach is the line under "I would:" (said once).
        assert last == "Access for Dana Whitfield"
        assert "look up and manage the Lakeside calendar" in question
        assert "To see the meeting times." in question
        assert not IDS.search(question)
        assert "↩ Dana Whitfield: any follow ups?" in ask
        assert len(ask) <= 400
    asyncio.run(scenario())


def _access_pending(m, *, chat="imessage:dana", name="Dana Whitfield", sender="+15595550100"):
    req = m.store.create_request(chat_id=chat, sender=sender, sender_name=name, mode="imessage", subject="",
                                 original_message="check the club calendar", summary="check the club calendar",
                                 scopes=["web"], prompt="check the club calendar", state="running",
                                 task_id=m.store.create_task("club calendar")["id"])
    return req


def test_his_yes_in_any_words_resumes_the_original_request_not_a_new_one(tmp_path):
    async def scenario():
        m, sent = make_manager(tmp_path)
        req = _access_pending(m)
        status = {"access_request": {"scopes": ["calendar"], "why": "To see the times."},
                  "session_id": "s-orig", "access_ask_count": 1}
        assert await m.handle_access_ask(req, status) is None
        before = m.store._db.execute("SELECT COUNT(*) AS n FROM requests").fetchone()["n"]
        resumed = []

        async def execute(r, **kw):
            resumed.append((r.id, r.chat_id, kw))
        m.execute = execute
        await robin(m, "Yes, do this.")
        after = m.store._db.execute("SELECT COUNT(*) AS n FROM requests").fetchone()["n"]
        assert after == before, "his yes must not start a new request"
        assert resumed and resumed[0][0] == req.id and resumed[0][1] == "imessage:dana"
        assert resumed[0][2]["resume_session"] == "s-orig" and resumed[0][2]["continuation"].startswith("Access granted")
        assert "calendar" in m.store.get_request(req.id).scopes
    asyncio.run(scenario())


def test_his_no_in_any_words_refuses_and_the_original_carries_on(tmp_path):
    async def scenario():
        m, sent = make_manager(tmp_path)
        req = _access_pending(m)
        await m.handle_access_ask(req, {"access_request": {"scopes": ["calendar"], "why": "x"}, "session_id": "s"})
        resumed = []

        async def execute(r, **kw):
            resumed.append((r.id, kw))
        m.execute = execute
        await robin(m, "nope, leave it")
        assert resumed and resumed[0][0] == req.id and "Robin said no" in resumed[0][1]["continuation"]
        assert "calendar" in m.store.get_request(req.id).status["access_refused"]
    asyncio.run(scenario())


def test_a_thumbs_up_on_the_access_ask_resumes_the_original(tmp_path):
    async def scenario():
        m, sent = make_manager(tmp_path)
        req = _access_pending(m)
        await m.handle_access_ask(req, {"access_request": {"scopes": ["calendar"], "why": "x"}, "session_id": "s"})
        resumed = []

        async def execute(r, **kw):
            resumed.append(r.id)
        m.execute = execute
        await robin(m, "[inkbox:imessage_reaction]", reaction="like", reply_to_id=provider_id_of(m, req.id))
        assert resumed == [req.id]
    asyncio.run(scenario())


def test_a_longer_message_after_an_ask_is_not_taken_as_its_answer():
    assert wording.yes_or_no("Yes, do this.") == "yes"
    assert wording.yes_or_no("go ahead") == "yes"
    assert wording.yes_or_no("nope, leave it") == "no"
    for text in ("yes but only the frontend", "what would it read?", "find me a flight to riverton",
                 "Yes do this for the group and also look at the backend please"):
        assert wording.yes_or_no(text) == "", text


# -- C: the answer to the chat the work was asked in is never held ------------------------


def test_owners_task_answers_where_he_asked_even_from_a_later_request(tmp_path, monkeypatch):
    m, _ = group_manager(tmp_path)
    first = group_request(m)
    task_id = m.store.task_id_for_request(first.id)
    later = m.store.create_request(chat_id="imessage:" + "robin-conv", sender="+15550100001", sender_name="Robin",
                                   mode="imessage", subject="", original_message="Yes, do this.", summary="go",
                                   scopes=[], prompt="go", state="running", task_id=task_id)
    monkeypatch.setattr(m, "_asked_by_owner", lambda r: True)
    assert m._answers_owner_in_place(first, GROUP)
    assert m._answers_owner_in_place(later, GROUP), "the group he asked in stays the work's home"
    assert not m._answers_owner_in_place(later, "tg:-999"), "any other chat is still held"


def test_someone_elses_task_gets_no_such_home(tmp_path):
    m, _ = group_manager(tmp_path)
    first = group_request(m, sender="telegram:4242", name="Sam Lee")
    assert not m._answers_owner_in_place(first, GROUP)


# -- D: his code, read-only, always fresh -------------------------------------------------


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@x", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                        "HOME": str(cwd)})


def test_code_reader_lists_searches_reads_and_sees_new_commits(tmp_path, monkeypatch):
    from inkbox_claude.gate import coderead
    src = tmp_path / "src"
    (src / "src" / "pages").mkdir(parents=True)
    (src / "src" / "pages" / "Case.tsx").write_text("export function Case() {\n  return useCase();\n}\n")
    (src / "README.md").write_text("brightpath\n")
    _git("init", "-q", "-b", "main", cwd=src)
    _git("add", "-A", cwd=src)
    _git("commit", "-qm", "first", cwd=src)
    code = tmp_path / "code"
    code.mkdir()
    _git("clone", "-q", "--bare", str(src), str(code / "brightpath-frontend.git"), cwd=tmp_path)
    _git("config", "remote.origin.fetch", "+refs/heads/*:refs/heads/*", cwd=code / "brightpath-frontend.git")
    monkeypatch.setenv("GATE_CODE_DIR", str(code))
    monkeypatch.setenv("GATE_CODE_REPOS", "Bright-Ventures/brightpath-frontend")
    coderead._fetched.clear()

    assert "brightpath-frontend" in coderead.code_list({})
    listing = coderead.code_list({"repo": "frontend"})
    assert "src/pages/Case.tsx" in listing and "README.md" in listing
    hits = coderead.code_search({"query": "usecase", "repo": "brightpath-frontend"})
    assert "brightpath-frontend/src/pages/Case.tsx:2:" in hits
    read = coderead.code_read({"repo": "frontend", "path": "src/pages/Case.tsx"})
    assert "    2    return useCase();" in read
    assert coderead.code_read({"repo": "frontend", "path": "../../etc/passwd"}).startswith("Give the file's path")
    assert "No file" in coderead.code_read({"repo": "frontend", "path": "nope.ts"})
    assert "first" in coderead.code_log({"repo": "frontend"})

    (src / "src" / "pages" / "Case.tsx").write_text("export function Case() {\n  return useCaseFixed();\n}\n")
    _git("commit", "-qam", "fix the case page", cwd=src)
    coderead._fetched.clear()      # the minute between fetches has passed
    assert "useCaseFixed" in coderead.code_read({"repo": "frontend", "path": "src/pages/Case.tsx"})
    assert "fix the case page" in coderead.code_log({"repo": "frontend", "path": "src/pages"})


def test_code_scope_is_read_only_and_in_the_tree():
    from inkbox_claude.gate.jevagent import VIRTUAL_TOOLS, is_write_tool
    assert SCOPES["brightpath_code_read"]["read"] is True
    assert SCOPE_TREE_ALWAYS["brightpath_code"] == ["brightpath_code_read"]
    assert "frontend" in SCOPE_TREE_SYSTEMS["brightpath_code"].lower()
    tools = [t for t in tools_for(["brightpath_code_read"]) if t.startswith("mcp__host__code_")]
    assert sorted(tools) == sorted(["mcp__host__code_list", "mcp__host__code_search",
                                    "mcp__host__code_read", "mcp__host__code_log"])
    assert all(t in VIRTUAL_TOOLS and not is_write_tool(t) for t in tools)

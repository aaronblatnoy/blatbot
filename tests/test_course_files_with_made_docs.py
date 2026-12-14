"""Both fixes in one tree: reading a downloaded course file, and looking at a made document.

A school run may hold both an LMS download tool and a Google Docs tool (2026-12-13).
It must get read_course_file and look_at_made_file together, with the units refusal, the course file
read and ask_owner's wrong-parameter answer all still working. Invented content only.
"""

import asyncio
from types import SimpleNamespace

from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

from inkbox_claude.gate import coursefiles, docunits, hosttools, madedocs, outcomes, permhook, workactions
from inkbox_claude.gate import executor as executor_module
from inkbox_claude.gate.executor import Executor
from inkbox_claude.gate.store import Request, sha256

DOWNLOAD = "mcp__brightspace__bs_download_topic"
BATCH = "mcp__marlow-drive__batch_update_doc"
EXPORT = "mcp__marlow-drive__export_doc_to_pdf"
BAD = {"document_id": "d", "operations": [{"type": "update_paragraph_style", "start_index": 1, "end_index": 9,
                                           "line_spacing": 100}]}


def _request():
    prompt = "Read the memo directions on the course site, then format my memo and export it to PDF."
    return Request(id=4242, chat_id="owner", sender="Robin", sender_name="Robin", mode="telegram", subject="",
                   original_message=prompt, summary=prompt, scopes=[], prompt=prompt, prompt_sha256=sha256(prompt),
                   state="approved", revision=0, status={}, raw_output=None, created_at=0, updated_at=0)


class Scripted:
    def __init__(self, calls):
        self.calls, self.decisions = calls, []

    async def __call__(self, prompt, options):
        self.options = options
        for i, (name, args) in enumerate(self.calls):
            hook = options.hooks["PreToolUse"][0].hooks[0]
            out = await hook({"tool_name": name, "tool_input": args}, f"call-{i}", None)
            self.decisions.append((name.split("__")[-1], out["hookSpecificOutput"]["permissionDecision"],
                                   out["hookSpecificOutput"]["permissionDecisionReason"]))
        yield AssistantMessage(content=[TextBlock(text="Done.")], model="example-model")
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                            session_id="example-session")


def test_a_school_run_gets_both_tools_both_rules_and_both_hooks(monkeypatch, tmp_path):
    monkeypatch.setattr(executor_module, "tools_for", lambda scopes: [DOWNLOAD, BATCH, EXPORT])
    monkeypatch.setattr(workactions, "offered_tools", lambda req: [])
    script = Scripted([(BATCH, BAD), (coursefiles.TOOL, {"file": "Memo Rubric.pdf"}),
                       (madedocs.LOOK_TOOL, {"file_id": "x"})])
    monkeypatch.setattr(executor_module, "query", script)
    asyncio.run(Executor(mcp_server=None, cwd=str(tmp_path)).run(_request(), from_owner=True))
    tools = script.options.allowed_tools
    assert coursefiles.TOOL in tools and madedocs.LOOK_TOOL in tools
    prompt = script.options.system_prompt["append"]
    assert coursefiles.RULE in prompt and madedocs.RULE in prompt and docunits.UNIT_WORDS in prompt
    assert "PostToolUse" in script.options.hooks and "Stop" in script.options.hooks
    by_tool = {name: (decision, reason) for name, decision, reason in script.decisions}
    assert by_tool["batch_update_doc"][0] == "deny" and "multiple of single spacing" in by_tool["batch_update_doc"][1]
    assert by_tool["read_course_file"][0] == "allow" and by_tool["look_at_made_file"][0] == "allow"


def test_the_host_server_registers_both_tools(monkeypatch):
    import claude_agent_sdk

    def fake_tool(name, description, schema):
        return lambda fn: SimpleNamespace(name=name, handler=fn)
    monkeypatch.setattr(claude_agent_sdk, "tool", fake_tool)
    monkeypatch.setattr(claude_agent_sdk, "create_sdk_mcp_server", lambda **kw: kw)
    names = {t.name for t in hosttools.sdk_server(request=_request())["tools"]}
    assert {"read_course_file", "look_at_made_file"} <= names


def test_the_course_file_read_works_in_the_merged_tree(tmp_path, monkeypatch):
    (tmp_path / "notes.txt").write_text("Directions: one inch margins, invented course.")
    monkeypatch.setattr(coursefiles, "roots", lambda: [str(tmp_path)])
    text, images = asyncio.run(coursefiles.read({"file": "notes.txt"}))
    assert "one inch margins" in text and not images


def test_ask_owners_wrong_parameter_answer_is_intact(monkeypatch):
    monkeypatch.setattr(outcomes, "ask_enabled", lambda: True)
    req = SimpleNamespace(id=77, status={}, schedule_id=None, chat_id="owner", scopes=[], mode="telegram",
                          sender="telegram:1", prompt="", original_message="", summary="")
    decision, reason, kind = permhook.decide(req, outcomes.ASK_TOOL, {"text": "Which template should I use?",
                                                                     "kind": "input"}, [outcomes.ASK_TOOL],
                                             from_owner=True, protected=[], manager=None, confirm_sends=False,
                                             owner_handle=lambda *a: True)
    assert (decision, kind) == ("deny", "ask") and "parameter named question, not text" in reason

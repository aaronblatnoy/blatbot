import json

from inkbox_claude.gate.executor import session_parked_on_deferred


def _write(tmp_path, monkeypatch, sid, rows):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    d = tmp_path / "projects" / "-x"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sid}.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")


def test_session_parked_only_while_a_held_call_is_unanswered(tmp_path, monkeypatch):
    held = {"type": "attachment", "attachment": {"type": "hook_deferred_tool", "toolUseID": "toolu_A", "toolName": "mcp__host__send_message"}}
    answer = {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_A", "content": "sent"}]}}
    _write(tmp_path, monkeypatch, "s-parked", [{"type": "user"}, held, held])
    _write(tmp_path, monkeypatch, "s-answered", [held, answer, {"type": "user"}])
    assert session_parked_on_deferred("s-parked") is True
    assert session_parked_on_deferred("s-answered") is False
    assert session_parked_on_deferred("s-missing") is False

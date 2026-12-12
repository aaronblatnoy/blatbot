"""The console's architecture read (`GET /console/api/architecture`): the parts no other read
lists, each looked up from the code that runs it. Throwaway sqlite store, no network."""

from __future__ import annotations

from aiohttp import web

from inkbox_claude.console import api, routes
from inkbox_claude.gate import notify
from inkbox_claude.gate import settings as gate_settings
from inkbox_claude.gate.store import Store


def _parts(store, group):
    return [p for p in api.architecture(None, store)["parts"] if p["group"] == group]


def test_decide_parts_are_the_graph_nodes(tmp_path):
    store = Store(str(tmp_path / "console.db"))
    keys = [p["key"] for p in _parts(store, "decide")]
    for node in ("pick_task", "judge_action", "write_reply", "build_request", "finalize"):
        assert node in keys
    assert not any(k.startswith("__") for k in keys)
    assert next(p for p in _parts(store, "decide") if p["key"] == "pick_task")["name"] == "Pick task"


def test_memory_parts_count_saved_texts(tmp_path):
    store = Store(str(tmp_path / "console.db"))
    store.save_text("Intro note", "Exact words, kept as written.")
    memory = {p["key"]: p for p in _parts(store, "memory")}
    assert {"task_ledger", "brain_graph", "notes_vault", "saved_texts", "learned_notes", "owner_context"} <= set(memory)
    assert memory["saved_texts"]["active"] is True and memory["saved_texts"]["count"] == 1


def test_speaking_parts_follow_the_notify_switches(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "console.db"))
    monkeypatch.setenv("NOTIFY_GOALS", "1")
    monkeypatch.delenv("NOTIFY_ALL", raising=False)
    gate_settings.invalidate()
    try:
        speaking = {p["key"]: p for p in _parts(store, "speaking")}
        assert set(speaking) == {switch for switch, _ in notify.TOPICS.values()}
        assert speaking["NOTIFY_GOALS"]["active"] is True
        assert speaking["NOTIFY_GOALS"]["name"] == "Goals"
    finally:
        gate_settings.invalidate()


def test_one_unreadable_part_leaves_the_others(tmp_path, monkeypatch, caplog):
    store = Store(str(tmp_path / "console.db"))
    from inkbox_claude.gate import decidegraph

    def broken():
        raise RuntimeError("no graph")
    monkeypatch.setattr(decidegraph, "graph", broken)
    with caplog.at_level("WARNING"):
        groups = {p["group"] for p in api.architecture(None, store)["parts"]}
    assert "decide" not in groups and {"runs", "memory", "speaking"} <= groups
    assert "the decide parts could not be read (RuntimeError: no graph)" in caplog.text    # never dropped silently


def test_route_is_registered_read_only():
    app = web.Application()
    routes.register(app, gateway=type("Gateway", (), {})())
    methods = {(r.method, r.resource.canonical) for r in app.router.routes() if r.resource is not None}
    assert ("GET", "/console/api/architecture") in methods
    assert ("POST", "/console/api/architecture") not in methods

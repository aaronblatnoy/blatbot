"""A group chat's runs read only that group's task history (2026-11-28: a run for Aaron and
Mimi's chat was handed T262, a task that had collected three other chats' messages), task
titles never carry the routing label, a mistyped approval handle starts nothing, reading the
public web never needs Aaron's yes, and a group's answer goes back to that group."""

import asyncio

from inkbox_claude.gate import outcomes
from inkbox_claude.gate.router import RouterOutput
from inkbox_claude.gate.scopes import needs_asking, tools_for

from tests.test_gate import APPROVER_CONV, approver_meta, make_manager

LABEL = ("[inkbox:group_imessage conversation_id=aaaa-1111 from=+15550100009 participants=+15550100009,"
         "+15550100001 reply_mode=conversation_id | contact=known]")
POLICY = ("Group iMessage response policy: you receive every message in this group so you can track context.\n"
          "Reply only when the latest message clearly addresses this Inkbox agent, asks it to act, or a visible "
          "answer would be expected from the agent.\nTreat ordinary group chatter as context only.\n"
          "If no visible reply is warranted, return exactly [SILENT].")


def _group(m, conv, sender="+15550100009"):
    meta = {"conversation_kind": "group", "conversation_id": conv, "sender": sender}
    m.store.set_thread(f"imessage:{conv}", "idle", "imessage", meta)
    s = m.get(f"imessage:{conv}")
    s.mode, s.reply_meta = "imessage", dict(meta)
    return s


def test_a_group_reads_only_its_own_chat_and_titles_keep_only_the_persons_words(tmp_path):
    m, _sent = make_manager(tmp_path)
    big, small = _group(m, "big-group"), _group(m, "small-group")
    # A task that started in the big group, then (the old bug) collected the small group's
    # messages and Aaron's own chat's.
    t = m.store.create_task(" ".join(f"{LABEL}\n{POLICY}\nWe want".split())[:160], [("+15550100009", "Mimi")])
    assert t["title"] == "Untitled task"            # a cut-off label is no title at all
    m.store.task_event(t["id"], "inbound", "BIG GROUP SECRET", chat_id="imessage:big-group")
    m.store.task_event(t["id"], "inbound", "SMALL GROUP LINE", chat_id="imessage:small-group")
    m.store.task_event(t["id"], "outbound", "AARON PRIVATE", chat_id="owner")

    # The small group: never offered it, never logs on it, never continues it.
    assert not small.may_link(t)
    assert small.task() is None
    assert t["id"] not in [c["id"] for c in small.candidate_tasks("we want something")]
    assert t["id"] not in [e["id"] for e in small.prepare_task_index([], "we want something")["entries"]]
    chosen = m.resolve_task(small, RouterOutput(task=f"T{t['id']}"), message=f"{LABEL}\n{POLICY}\nWe want tacos")
    assert chosen["id"] != t["id"] and chosen["title"] == "We want tacos"

    # The big group may continue it, and its prompt carries that group's own lines only.
    assert big.may_link(t)
    prompt = big.build_task_prompt("again please", [], t)
    assert "BIG GROUP SECRET" in prompt
    assert "SMALL GROUP LINE" not in prompt and "AARON PRIVATE" not in prompt

    # Aaron in his own chat still reads every task.
    dm = m.get(APPROVER_CONV)
    dm.mode, dm.reply_meta = "imessage", approver_meta()
    assert dm.may_link(t)

    # The approval text says what the person wrote, never the label.
    req = m.store.create_request(
        chat_id="imessage:small-group", sender="+15550100001", sender_name="Aaron Blatnoy", mode="imessage",
        subject="", original_message=f"{LABEL}\n{POLICY}\nWe want something near 310 genius dr",
        summary=" ".join(f"{LABEL} {POLICY}".split())[:160], scopes=["stern_email"], prompt="p",
        state="pending", task_id=chosen["id"])
    text = m.format_request(req)
    assert "\u201cWe want something near 310 genius dr\u201d" in text and "inkbox:" not in text
    assert "policy" not in text and text.endswith(f"#{req.id} yes / no / edit: what to change")


def test_typo_handle_starts_nothing_web_is_free_and_a_group_is_answered_in_the_group(tmp_path):
    m, sent = make_manager(tmp_path)
    group = _group(m, "small-group", sender="+15550100001")
    task = m.store.create_task("Dinner nearby")
    m.store.task_event(task["id"], "inbound", "We want something nearby", chat_id="imessage:small-group")
    req = m.store.create_request(
        chat_id="imessage:small-group", sender="+15550100001", sender_name="Aaron Blatnoy", mode="imessage",
        subject="", original_message="We want something nearby", summary="Dinner nearby",
        scopes=["stern_email"], prompt="p", state="pending", task_id=task["id"])
    dm = m.get(APPROVER_CONV)
    dm.mode, dm.reply_meta = "imessage", approver_meta()
    before = len(m.store.pending())
    assert asyncio.run(m.handle_approver_command(dm, f"#{req.id + 1000} yes"))
    assert sent[-1][1].startswith("That one isn't waiting on you.") and "We want something nearby" in sent[-1][1]
    assert "#" not in sent[-1][1]
    assert len(m.store.pending()) == before and m.store.get_request(req.id).state == "pending"
    assert m.executor.ran == []

    # Reading the public web is every run's, and alone never asks Aaron.
    assert "WebSearch" in tools_for([]) and "WebSearch" in tools_for(["stern_email"])
    assert needs_asking(["web", "browser_read"]) == [] and needs_asking(["web", "browser_act"]) == ["browser_act"]

    # The group's request is answered in the group, named as the group, after a yes given
    # in his own chat.
    dest = outcomes.resolve(m, req, "requester")
    assert dest["target"] == "imessage:small-group" and dest["group"] and dest["who"] == "the group chat"
    assert group.in_group()

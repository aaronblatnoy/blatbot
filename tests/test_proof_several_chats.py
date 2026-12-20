"""One review item posted in several chats (gate/proofdest.py, gate/proofreview.py, gate/localproof.py).

2026-12-15, the owner: "what if there were multiple places this could get approved ... if it is approved in one
place, it notices that, and in the other chat it says approved/ignored/commented on by x"; then "this would ONLY be
applicable to code reviews", "ONLY when i explicitly say to also send to whatever other group", and who may approve
in a turned-on group: "anyone in the chat". Nothing here touches Telegram: every Bot API call is replaced, sends go to
a list, and every person, chat, role and repository is invented.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from inkbox_claude import instance
from inkbox_claude.gate import localproof, proofdest, proofinbox, proofreview
from test_proof_review import CAPTION, OWNER, env  # noqa: F401
from test_proof_review_inbox import queued  # noqa: F401

TEAM = "-1009990001"            # an invented Telegram group
TEAM_NAME = "Harbor Crew"
OPEN = "-1009990002"
OPEN_NAME = "Lantern Room"
REVIEWER = "880000101"          # holds the role "builder"
STRANGER = "880000102"          # holds no role
GUEST = "880000103"             # no record at all
CODE = {"kind": "code", "repo": "example/shop", "pr": "41"}
ASKED = "post the checkout review in Harbor Crew too"


@pytest.fixture
def chats(env, tmp_path, monkeypatch):
    """The private allow-list: one group where the role "builder" approves, one where anyone in it may; a stealth
    to-do workstream. People: one with the role, one without."""
    folder = tmp_path / "instance"
    (folder / "private").mkdir(parents=True)
    (folder / "private" / "proofdest.yaml").write_text(
        "chats:\n"
        f"  - name: {TEAM_NAME}\n    chat_id: \"{TEAM}\"\n    proofs: true\n    kinds: [code]\n"
        "    approve: role:builder\n    comment: role:builder\n"
        f"  - name: {OPEN_NAME}\n    chat_id: \"{OPEN}\"\n    proofs: true\n    kinds: [code, email]\n"
        "    approve: members\n    comment: members\n"
        "  - name: Quiet Shed\n    chat_id: \"-1009990003\"\n    proofs: false\n    kinds: [code]\n")
    (folder / "private" / "todos.yaml").write_text(
        "workstreams:\n  - name: Shop\n  - name: Hidden Garden\n    stealth: true\n")
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(folder))
    instance.reset_private()
    store = env.m.store
    store.set_role("builder", ["web"])
    rev = store.create_person(display="Robin Vale", role="builder")
    store.upsert_contact("telegram", REVIEWER, person_id=rev["id"], source="manual")
    other = store.create_person(display="Sam Okafor", role="")
    store.upsert_contact("telegram", STRANGER, person_id=other["id"], source="manual")
    yield env
    instance.reset_private()


def send(env, *, to, **extra):
    payload = {"path": str(env.shot), "caption": CAPTION, "about": "checkout page", "to": to, "action": dict(CODE),
               "on_approve": "merge PR #41", "owner_said": ASKED, **extra}
    out = asyncio.run(localproof.send(env.m, payload))
    assert out["ok"], out
    return out


def item_of(env):
    return proofreview.items(env.m.store)[0]


def posting(env, chat):
    return next(p for p in item_of(env)["postings"] if p["chat"] == chat)


def tap(env, label, *, chat, user, name="", chat_type="supergroup"):
    item = item_of(env)
    p = posting(env, chat)
    data = proofreview._b(label, item["id"], {"Approve": "a", "Disapprove": "d", "Comment": "c"}[label])
    t = {"id": "q", "data": data["callback_data"], "chat_id": chat, "from_id": user, "chat_type": chat_type,
         "is_bot": False, "message_id": p["message_id"], "name": name}
    return asyncio.run(proofreview.tap(env.m, t))["result"]


def answered():
    from inkbox_claude import telegram
    return telegram.answer_tap.call_args.args[1]


def edits(env):
    """The card edits, as Outbox entries: (chat, text, buttons)."""
    return [(m["telegram_chat_id"], text, m["proof_card_edit"]["buttons"]) for _t, text, _mo, m in env.sent
            if "proof_card_edit" in m]


# --- where a proof may go --------------------------------------------------------------------------------------

def test_a_code_review_is_posted_in_his_chat_first_then_in_the_named_group(chats):
    out = send(chats, to=["me", TEAM_NAME])
    targets = [t for t, _x, _m, meta in chats.sent if "telegram_buttons" in meta]
    assert targets == [f"tg:{OWNER}", f"tg:{TEAM}"]
    item = item_of(chats)
    assert [p["chat"] for p in item["postings"]] == [OWNER, TEAM]
    assert all(p["message_id"] for p in item["postings"])
    assert item["owner_said"] == ASKED and out["postings"] == [{"to": TEAM_NAME,
                                                                "message_id": posting(chats, TEAM)["message_id"]}]
    # His words asking for it are never shown in the group.
    assert all(ASKED not in text for t, text, _m, _meta in chats.sent if t == f"tg:{TEAM}")


def test_an_unlisted_chat_is_refused(chats):
    with pytest.raises(localproof.Refused, match="not turned on for proofs"):
        send(chats, to=["me", "Some Other Group"])
    with pytest.raises(localproof.Refused, match="not turned on for proofs"):
        send(chats, to=["Quiet Shed"])
    assert chats.sent == [] and proofreview.items(chats.m.store) == []


def test_only_a_code_review_may_go_to_a_group(chats):
    with pytest.raises(localproof.Refused, match="only a code review"):
        asyncio.run(localproof.send(chats.m, {"path": str(chats.shot), "caption": CAPTION, "to": [OPEN_NAME],
                                              "on_approve": "send the newsletter", "owner_said": ASKED}))
    assert chats.sent == []


def test_a_group_posting_needs_his_explicit_ask(chats):
    with pytest.raises(localproof.Refused, match="explicit ask"):
        send(chats, to=[TEAM_NAME], owner_said="")
    assert chats.sent == []


def test_a_stealth_proof_named_for_a_group_is_refused(chats):
    with pytest.raises(localproof.Refused, match="never leaves the owner.s own chat"):
        send(chats, to=[TEAM_NAME], workstream="Hidden Garden")
    # From its Blatbot task's workstream too, with no field given.
    store = chats.m.store
    from inkbox_claude.gate import workstreams
    task = store.create_task("Secret garden page", [])
    workstreams.set_task(store, int(task["id"]), "Hidden Garden", "test", force=True)
    with pytest.raises(localproof.Refused, match="never leaves the owner.s own chat"):
        send(chats, to=[TEAM_NAME], **{"from": {"task_id": int(task["id"])}})
    # An explicit workstream Blatbot does not know is refused rather than guessed.
    with pytest.raises(localproof.Refused, match="not one Blatbot knows"):
        send(chats, to=[TEAM_NAME], workstream="Nowhere Lane")
    assert chats.sent == []


def test_dry_run_reports_each_destination_and_who_could_act(chats):
    out = asyncio.run(localproof.send(chats.m, {"path": str(chats.shot), "caption": CAPTION, "to": [TEAM_NAME, OPEN_NAME],
                                                "action": dict(CODE), "on_approve": "merge PR #41",
                                                "owner_said": ASKED, "dry_run": True}))
    would = out["would_send"]
    assert [d["to"] for d in would["to"]] == ["me", TEAM_NAME, OPEN_NAME]
    assert would["to"][1]["approve"] == "the owner or people with the role builder"
    assert would["to"][2]["approve"] == "people in this chat" and would["owner_said"] == ASKED
    assert chats.sent == [] and proofreview.items(chats.m.store) == []


def test_an_item_in_his_own_chat_only_has_no_postings(chats):
    send(chats, to=["me"])
    assert "postings" not in item_of(chats)


# --- taps from several chats ---------------------------------------------------------------------------------

def test_a_tap_from_someone_not_allowed_changes_nothing_and_ships_nothing(chats, queued):
    send(chats, to=[TEAM_NAME])
    before = len(chats.sent)
    assert tap(chats, "Approve", chat=TEAM, user=STRANGER) == "refused"
    assert answered() == "Only the owner or people with the role builder can press Merge or Don't merge on this."
    item = item_of(chats)
    assert item["status"] == "open" and item.get("reviews") == []
    assert queued == [] and len(chats.sent) == before and edits(chats) == []


def test_a_role_member_approves_in_the_group_and_every_posting_shows_who(chats, queued):
    send(chats, to=[TEAM_NAME])
    assert tap(chats, "Approve", chat=TEAM, user=REVIEWER) == "approved"
    item = item_of(chats)
    assert item["status"] == "approved" and item["closed_by"]["name"] == "Robin Vale"
    shown = {chat: (text.splitlines()[-1], buttons) for chat, text, buttons in edits(chats)}
    assert shown[OWNER] == (f"Merge, chosen by Robin Vale in {TEAM_NAME}", [])
    assert shown[TEAM] == ("Merge, chosen by Robin Vale", [])
    # The tap is a review with its origin, on its way into the event inbox, labelled as someone else's.
    review = item["reviews"][0]
    assert review["verdict"] == "approve" and review["tap"]["chat"] == TEAM and review["tap"]["tg_id"] == REVIEWER
    assert review["tap"]["button"] == "approve" and review["tap"]["message_id"] == posting(chats, TEAM)["message_id"]
    said = review["payload"]["review"]
    assert said["by"] == "Robin Vale" and said["by_owner"] is False and said["allowed_to_approve"] is True
    assert len(queued) == 1


def test_his_own_tap_in_a_group_posting_works(chats, queued):
    send(chats, to=[TEAM_NAME])
    assert tap(chats, "Approve", chat=TEAM, user=OWNER) == "approved"
    item = item_of(chats)
    assert item["status"] == "approved" and item["closed_by"]["owner"] is True
    shown = {chat: text.splitlines()[-1] for chat, text, _b in edits(chats)}
    assert shown[OWNER] == f"Merge, chosen by {instance.OWNER_FIRST} in {TEAM_NAME}"
    assert item["reviews"][0]["payload"]["review"]["by_owner"] is True


def test_a_second_tap_after_closure_is_answered_and_changes_nothing(chats, queued):
    send(chats, to=[TEAM_NAME, OPEN_NAME])
    assert tap(chats, "Disapprove", chat=OPEN, user=GUEST, name="Kit Marlow") == "disapproved"
    n_edits = len(edits(chats))
    assert tap(chats, "Approve", chat=TEAM, user=OWNER) == "already"
    assert answered() == "Already chosen by Kit Marlow: Don't merge."
    assert tap(chats, "Approve", chat=OWNER, user=OWNER, chat_type="private") == "already"
    item = item_of(chats)
    assert item["status"] == "disapproved" and len(edits(chats)) == n_edits and item["reviews"] == []


def test_anyone_in_a_members_chat_may_approve_and_gets_a_record(chats, queued):
    send(chats, to=[OPEN_NAME])
    assert tap(chats, "Approve", chat=OPEN, user=GUEST, name="Kit Marlow") == "approved"
    found = chats.m.store.resolve_handles([f"telegram:{GUEST}"])
    assert found["person"] == "Kit Marlow" and found["person_id"]
    assert {chat: text.splitlines()[-1] for chat, text, _b in edits(chats)}[OWNER] == \
        f"Merge, chosen by Kit Marlow in {OPEN_NAME}"


def test_a_tap_where_the_chat_was_turned_off_since_is_refused(chats, queued):
    send(chats, to=[OPEN_NAME])
    folder = Path(instance.instance_dir()) / "private" / "proofdest.yaml"
    folder.write_text("chats: []\n")
    instance.reset_private()
    assert tap(chats, "Approve", chat=OPEN, user=GUEST, name="Kit Marlow") == "refused"
    assert item_of(chats)["status"] == "open"


# --- comments by other people ---------------------------------------------------------------------------------

def test_a_comment_by_another_person_is_delivered_labelled_and_not_as_his(chats, queued):
    send(chats, to=[TEAM_NAME], **{"from": {"session_id": "sess-abc-123", "host": "laptop"}})
    assert tap(chats, "Comment", chat=TEAM, user=REVIEWER) == "comment"
    question = chats.sent[-1]
    assert question[0] == f"tg:{TEAM}" and question[3]["telegram_reply_to"] == posting(chats, TEAM)["message_id"]
    # Someone else's message in that chat is not taken; theirs is.
    assert not asyncio.run(proofreview.posting_comment(chats.m, TEAM, STRANGER, "unrelated chatter"))
    assert asyncio.run(proofreview.posting_comment(chats.m, TEAM, REVIEWER, "the total is cut off on phones"))
    item = item_of(chats)
    assert item["status"] == "open"
    assert item["comments"][-1]["text"] == "the total is cut off on phones"
    assert item["comments"][-1]["by"]["name"] == "Robin Vale"
    review = item["reviews"][-1]
    said = review["payload"]["review"]
    assert said["by"] == "Robin Vale" and said["by_owner"] is False and said["role"] == "builder"
    words = proofinbox.render(review["payload"])
    assert words.startswith("Review from Robin Vale (builder) in Harbor Crew, not his words")
    assert "Their words, exactly: \"the total is cut off on phones\"" in words and "His words" not in words
    # Every posting shows the comment and keeps its buttons (the item is still open).
    shown = {chat: (text.splitlines()[-1], bool(b)) for chat, text, b in edits(chats)}
    assert shown[OWNER] == (f"Comment from Robin Vale in {TEAM_NAME}", True)
    assert shown[TEAM] == ("Comment from Robin Vale", True)


def test_his_own_review_still_reads_as_his(chats, queued):
    send(chats, to=["me"], **{"from": {"session_id": "sess-abc-124", "host": "laptop"}})
    data = item_of(chats)
    payload = proofreview.payload_of(data["id"], data, {"n": 1, "verdict": "comment", "words": "tighten it"})
    assert payload["review"]["by"] == instance.OWNER_FIRST and "by_owner" not in payload["review"]
    words = proofinbox.render(payload)
    assert "This is his review" in words and "His words, exactly: \"tighten it\"" in words


def test_a_disapprove_with_no_words_lapses_as_disapproved_by_that_person(chats, queued, monkeypatch):
    send(chats, to=[OPEN_NAME])
    assert tap(chats, "Disapprove", chat=OPEN, user=GUEST, name="Kit Marlow") == "disapproved"
    assert {chat: text.splitlines()[-1] for chat, text, _b in edits(chats)}[OPEN] == "Don't merge, chosen by Kit Marlow"
    monkeypatch.setattr(proofreview, "ANSWER_WINDOW_S", -1)
    assert asyncio.run(proofreview.lapse(chats.m)) == 1
    review = item_of(chats)["reviews"][-1]
    assert review["verdict"] == "disapprove" and review["words"] == ""
    assert review["payload"]["review"]["by"] == "Kit Marlow"


def test_the_allow_list_reads_only_known_rules(chats):
    rows = {c["name"]: c for c in proofdest.config()}
    assert rows[TEAM_NAME]["approve"] == "role:builder" and rows[OPEN_NAME]["kinds"] == ["code"]
    assert rows["Quiet Shed"]["proofs"] is False


def test_the_example_config_turns_nothing_on(tmp_path, monkeypatch):
    folder = tmp_path / "instance"
    (folder / "private").mkdir(parents=True)
    example = Path(__file__).resolve().parent.parent / "docs" / "proofdest.example.yaml"
    (folder / "private" / "proofdest.yaml").write_text(example.read_text())
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(folder))
    instance.reset_private()
    try:
        assert proofdest.config() == []
    finally:
        instance.reset_private()


def test_the_payload_keeps_his_ask_with_the_item(chats, queued):
    send(chats, to=[TEAM_NAME])
    assert tap(chats, "Approve", chat=TEAM, user=REVIEWER) == "approved"
    stored = item_of(chats)["reviews"][0]["payload"]["stored"]
    assert stored["owner_said"] == ASKED and json.dumps(stored)


def test_a_tap_carries_the_name_telegram_gives_and_a_caption_edit_drops_the_buttons(tmp_path, monkeypatch):
    from inkbox_claude import telegram
    t = telegram.parse_tap({"callback_query": {"id": "9", "data": "tick:0a1b2c3d:a",
                                               "from": {"id": 880000104, "first_name": "Ada", "last_name": "Quill"},
                                               "message": {"message_id": 7, "chat": {"id": -1009990001,
                                                                                     "type": "supergroup",
                                                                                     "title": "Harbor Crew"}}}})
    assert t["name"] == "Ada Quill" and t["chat_title"] == "Harbor Crew" and t["chat_type"] == "supergroup"
    monkeypatch.setenv("TELEGRAM_SHADOW", "1")
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    asyncio.run(telegram.edit_caption("-1009990001", "7", "Checkout\n\nApproved by Ada Quill"))
    row = json.loads((tmp_path / "shadow" / "telegram.jsonl").read_text().splitlines()[-1])
    assert row["method"] == "editMessageCaption" and row["payload"]["reply_markup"] == {"inline_keyboard": []}
    assert row["payload"]["caption"].endswith("Approved by Ada Quill")

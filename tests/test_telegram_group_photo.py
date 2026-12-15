"""Setting a Telegram group's photo (gate/tgphoto.py).

2026-12-14: asked to make a logo a group's photo, a run said its Telegram access could not do that and told
the owner the steps to do it in the app. The owner's own account sets a group's photo (Telethon's
EditChatPhotoRequest / channels.EditPhotoRequest) where he is an admin, and the bot does (setChatPhoto) where
it is an admin with the right to change the group's info. A group's photo is a change every member sees, so
it waits for his yes unless his own request named the group and the image."""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import executor, hosttools, jevagent, permhook, replystyle, scopes, tgphoto, tgread

OWNER = "owner@example.com"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
GROUP = "Robotics Club Board"


def owner_handle(value, protected):
    return str(value).strip().lower() == OWNER


class FakeStore:
    def __init__(self, status=None):
        self.status = status

    def settings(self):
        return {}

    def get_request(self, _rid):
        return None if self.status is None else SimpleNamespace(id=7, status=self.status)

    def thread_route(self, _chat):
        return {"meta": {}}


class FakeManager:
    def __init__(self, owner=True, status=None):
        self.store = FakeStore(status)
        self.owner = owner

    def _asked_by_owner(self, _req):
        return self.owner


def req(words, *, status=None, schedule_id=None, created_at=1_800_000_000.0, chat_id="owner"):
    return SimpleNamespace(id=7, status=dict(status or {}), schedule_id=schedule_id, chat_id=chat_id, scopes=[],
                           mode="telegram", sender="telegram:1", prompt="", original_message=words, summary="",
                           created_at=created_at)


def decide(r, args, *, from_owner=True, manager=None):
    return permhook.decide(r, tgphoto.TOOL, args, [tgphoto.TOOL], from_owner=from_owner, protected=[OWNER],
                           manager=manager or FakeManager(owner=from_owner), confirm_sends=False,
                           owner_handle=owner_handle)


@pytest.fixture
def png(tmp_path):
    p = tmp_path / "club-logo-square.png"
    p.write_bytes(PNG)
    return str(p)


# ---- when it runs at once, and when it waits for his yes -------------------------------------------------

def test_his_own_request_naming_the_group_and_the_image_runs_at_once(png):
    r = req(f"make club-logo-square the photo of the {GROUP} chat")
    assert decide(r, {"chat": GROUP, "image": png}) == ("allow", "", "")


def test_a_small_typo_in_the_group_name_still_names_it(png):
    # The message that started this said "Spirng" for "Spring".
    r = req("set club-logo-square as the profile photo for Robotics Club Bord")
    assert decide(r, {"chat": GROUP, "image": png})[0] == "allow"


def test_an_image_he_did_not_name_waits_for_his_yes(png):
    decision, reason, kind = decide(req(f"make one of the white ones the photo for {GROUP}"),
                                    {"chat": GROUP, "image": png})
    assert decision == "defer" and kind == "destructive" and GROUP in reason


def test_a_group_he_did_not_name_waits_for_his_yes(png):
    assert decide(req("make club-logo-square the photo"), {"chat": GROUP, "image": png})[0] == "defer"


def test_a_generic_file_name_never_counts_as_naming_the_image(tmp_path):
    p = tmp_path / "photo.png"
    p.write_bytes(PNG)
    assert decide(req(f"set the photo of {GROUP}"), {"chat": GROUP, "image": str(p)})[0] == "defer"


@pytest.mark.parametrize("status,schedule_id", [
    ({}, 4),                                                    # a schedule
    ({"goal_event": {"goal_id": 1}}, None),                     # a goal's step
    ({"followup_id": 3}, None),                                 # a timer
    ({"suggestion_id": 2}, None),                               # a suggestion taken
])
def test_proactive_or_background_work_never_runs_it_at_once(png, status, schedule_id):
    r = req(f"make club-logo-square the photo of {GROUP}", status=status, schedule_id=schedule_id)
    assert decide(r, {"chat": GROUP, "image": png})[0] == "defer"


def test_someone_elses_request_waits_for_his_yes(png):
    r = req(f"make club-logo-square the photo of {GROUP}")
    r.chat_id = "tg:555"
    assert decide(r, {"chat": GROUP, "image": png}, from_owner=False,
                  manager=FakeManager(owner=False))[0] == "defer"


def test_an_image_sent_with_his_request_counts_as_named(monkeypatch):
    stored = "20270115-080000-photo.jpg"
    monkeypatch.setattr(tgphoto, "_stored", lambda image: (stored, {"chat_id": "-100777", "original_name": "photo.jpg"})
                        if image == stored else None)
    monkeypatch.setattr(tgphoto, "_request_chat", lambda _m, _r: "-100777")
    from datetime import datetime, timezone
    sent_at = datetime(2027, 1, 15, 8, 0, 0, tzinfo=timezone.utc).timestamp()
    r = req(f"[telegram group: {GROUP} | from: Owner]\nmake this our photo", created_at=sent_at + 30)
    assert decide(r, {"chat": GROUP, "image": stored})[0] == "allow"
    # The same file a day later is no longer "this".
    late = req(f"[telegram group: {GROUP} | from: Owner]\nmake this our photo", created_at=sent_at + 86400)
    assert decide(late, {"chat": GROUP, "image": stored})[0] == "defer"


def test_asked_inside_the_group_by_its_id_names_it(png, monkeypatch):
    monkeypatch.setattr(tgphoto, "_request_chat", lambda _m, _r: "-100777")
    assert decide(req("make club-logo-square our photo"), {"chat": "-100777", "image": png})[0] == "allow"
    assert decide(req("make club-logo-square our photo"), {"chat": "-100888", "image": png})[0] == "defer"


def test_it_stays_in_scope_like_any_tool(png):
    r = req(f"make club-logo-square the photo of {GROUP}")
    decision, _reason, kind = permhook.decide(r, tgphoto.TOOL, {"chat": GROUP, "image": png}, [], from_owner=True,
                                              protected=[OWNER], manager=FakeManager(), confirm_sends=False,
                                              owner_handle=owner_handle)
    assert decision == "deny" and kind == "scope"


# ---- the image -------------------------------------------------------------------------------------------

def test_a_jpeg_or_png_file_is_taken_and_anything_else_is_refused(tmp_path):
    good = tmp_path / "logo.jpg"
    good.write_bytes(JPG)
    data, label = asyncio.run(tgphoto.load_image(str(good)))
    assert data == JPG and label == "logo.jpg"
    text = tmp_path / "notes.png"
    text.write_bytes(b"not an image at all")
    with pytest.raises(ValueError, match="JPEG or PNG"):
        asyncio.run(tgphoto.load_image(str(text)))
    with pytest.raises(ValueError, match="no file"):
        asyncio.run(tgphoto.load_image(str(tmp_path / "missing.png")))


def test_an_image_over_ten_megabytes_is_refused(tmp_path):
    big = tmp_path / "big.png"
    big.write_bytes(PNG + b"\x00" * (tgphoto.MAX_BYTES + 1))
    with pytest.raises(ValueError, match="10 MB"):
        asyncio.run(tgphoto.load_image(str(big)))


def test_a_link_is_downloaded(monkeypatch):
    async def fake(url):
        assert url.startswith("https://")
        return PNG
    monkeypatch.setattr(tgphoto, "_download", fake)
    data, _label = asyncio.run(tgphoto.load_image("https://drive.example.com/uc?id=abc&export=download"))
    assert data == PNG


# ---- doing it ----------------------------------------------------------------------------------------------

class PhotoTransport(tgread.Transport):
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    async def set_photo(self, chat, path):
        assert os.path.isfile(path)
        self.calls.append((chat, open(path, "rb").read()))
        return self.answer


@pytest.fixture
def transport():
    holder = {}

    def use(answer):
        t = PhotoTransport(answer)
        tgread.set_transport(t)
        holder["t"] = t
        return t
    yield use
    tgread.set_transport(None)


def test_nobody_but_the_owner_or_his_yes_sets_it(png, transport):
    t = transport({"ok": True, "title": GROUP, "chat_id": -100777})
    out = asyncio.run(tgphoto.set_group_photo({"chat": GROUP, "image": png}, allowed=False))
    assert out == tgphoto.REFUSAL and t.calls == []


def test_it_is_set_through_his_account(png, transport):
    t = transport({"ok": True, "title": GROUP, "chat_id": -100777})
    out = asyncio.run(tgphoto.set_group_photo({"chat": GROUP, "image": png}, allowed=True))
    assert out.startswith("Done:") and GROUP in out and "your account" in out
    assert t.calls == [(GROUP, PNG)]


def test_the_bot_sets_it_where_his_account_is_not_an_admin(png, transport, monkeypatch):
    transport({"error": "the account is not an admin there", "admin": True, "title": GROUP, "chat_id": -100777})
    seen = {}

    async def bot(chat_id, data, kind):
        seen.update(chat_id=chat_id, data=data, kind=kind)
        return {"ok": True}
    monkeypatch.setattr(tgphoto, "_via_bot", bot)
    out = asyncio.run(tgphoto.set_group_photo({"chat": GROUP, "image": png}, allowed=True))
    assert out.startswith("Done:") and "the bot" in out
    assert seen == {"chat_id": "-100777", "data": PNG, "kind": "png"}


def test_when_neither_can_it_says_what_stopped_it_and_never_gives_steps(png, transport, monkeypatch):
    transport({"error": "the account is not an admin there", "admin": True, "title": GROUP, "chat_id": -100777})

    async def bot(_chat_id, _data, _kind):
        return {"error": "the bot is not an admin there"}
    monkeypatch.setattr(tgphoto, "_via_bot", bot)
    out = asyncio.run(tgphoto.set_group_photo({"chat": GROUP, "image": png}, allowed=True))
    assert out.startswith("ERROR: the photo was not changed")
    assert "not an admin" in out and "the bot" in out
    for direction in ("tap", "open the group", "you will need", "settings", "edit"):
        assert direction not in out.lower()


def test_a_person_is_not_a_group(png, transport, monkeypatch):
    transport({"error": "that is a person, not a group", "not_group": True, "chat_id": 42})

    async def bot(*_a):
        raise AssertionError("the bot is never tried for a person")
    monkeypatch.setattr(tgphoto, "_via_bot", bot)
    out = asyncio.run(tgphoto.set_group_photo({"chat": "Dana", "image": png}, allowed=True))
    assert out.startswith("ERROR: that is a person")


def test_the_bot_alone_needs_the_groups_id(png, transport, monkeypatch):
    t = transport({"ok": True})

    async def bot(chat_id, _data, _kind):
        return {"ok": True}
    monkeypatch.setattr(tgphoto, "_via_bot", bot)
    out = asyncio.run(tgphoto.set_group_photo({"chat": "-100777", "image": png, "via": "bot"}, allowed=True))
    assert out.startswith("Done:") and t.calls == []
    out = asyncio.run(tgphoto.set_group_photo({"chat": GROUP, "image": png, "via": "bot"}, allowed=True))
    assert out.startswith("ERROR") and "id" in out


def test_his_yes_on_the_card_lets_the_resumed_call_through(png):
    args = {"chat": GROUP, "image": png}
    status = {"deferred": {"name": tgphoto.TOOL, "input": dict(args)}, "deferred_decision": {"allow": True}}
    r = req("anything")
    assert tgphoto.confirmed_in(r, FakeManager(status=status), args)
    assert not tgphoto.confirmed_in(r, FakeManager(status={**status, "deferred_decision": {"allow": False}}), args)
    assert not tgphoto.confirmed_in(r, FakeManager(status=status), {**args, "chat": "Another group"})


def test_the_jev_engine_runs_it_only_for_the_owner_or_after_his_yes(png, transport):
    t = transport({"ok": True, "title": GROUP, "chat_id": -100777})
    box = jevagent.ToolBox(None, {}, manager=None, request=None)
    assert asyncio.run(box.call(tgphoto.TOOL, {"chat": GROUP, "image": png})) == tgphoto.REFUSAL
    box._confirmed = True
    assert asyncio.run(box.call(tgphoto.TOOL, {"chat": GROUP, "image": png})).startswith("Done:")
    assert len(t.calls) == 1


# ---- registered like the other Telegram account tools -------------------------------------------------

def test_it_is_registered_as_a_host_tool():
    assert tgphoto.TOOL in jevagent.VIRTUAL_TOOLS
    assert jevagent.is_write_tool(tgphoto.TOOL)
    assert not jevagent.is_outbound_message(tgphoto.TOOL, {"chat": GROUP, "image": "x.png"})
    assert scopes.TOOL_PURPOSE[tgphoto.TOOL] == tgphoto.PURPOSE
    from mcp import types as mt
    server = hosttools.sdk_server(is_commander=True)
    inst = server["instance"] if isinstance(server, dict) else server
    listed = asyncio.run(jevagent._call_server(inst, "tools/list", mt.ListToolsRequest, None))
    assert "telegram_set_group_photo" in {t.name for t in listed.tools}


# ---- never directions instead of the work ------------------------------------------------------------

def test_no_reply_hands_back_the_steps_to_do_it_himself():
    assert replystyle.NO_DIRECTIONS in replystyle.RULE
    assert "never tell the person how to do it themselves" in replystyle.NO_DIRECTIONS
    assert "never tell the person how to do it" in hosttools.NO_SUCH_ACCESS
    for prompt in (executor.EXECUTOR_SYSTEM, executor.SCHEDULE_EXECUTOR_SYSTEM):
        assert "never give them the steps to do it themselves" in prompt


def test_its_card_says_what_changes_where():
    from inkbox_claude.gate import askcard, cardtemplates
    call = {"tool": tgphoto.TOOL, "args": {"chat": GROUP, "image": "/runs/club-logo-square.png"}}
    r = SimpleNamespace(id=1, status={"confirm": call}, summary="Club photo", original_message="x", chat_id="owner",
                        sender="", sender_name="")
    kind, slots = askcard.template_slots(r, "")
    assert cardtemplates.fill(kind, slots) == f"Change the photo of {GROUP} on Telegram"
    assert askcard.describe(r, call["tool"], call["args"])["fields"] == ["to club-logo-square.png"]

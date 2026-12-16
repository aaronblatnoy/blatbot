"""Several pictures of one deliverable are ONE review item (gate/localproof.py send_many).

The pictures go together, in order, each with its own caption, as one album; right after them one message names
the deliverable and carries the single Approve / Disapprove / Comment row. Nothing here reaches Telegram: the
gateway's send is a stand-in that answers like the album sender, and every Bot API call is replaced.
Throwaway databases, made-up captions.
"""
from __future__ import annotations

import asyncio
import itertools
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import imagetool, localproof, proofreview
from test_proof_review import OWNER, make_manager, owner_meta

NAME = "Checkout page"
CAPTIONS = ["Desktop, empty cart", "Desktop, card form", "Phone, receipt"]


def shot(path, color="white"):
    from PIL import Image
    Image.new("RGB", (40, 30), color).save(path)
    return path


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(imagetool, "GENERATED_DIR", tmp_path / "generated")
    monkeypatch.setattr(telegram, "answer_tap", AsyncMock())
    monkeypatch.setattr(telegram, "edit_buttons", AsyncMock())
    m, sent = make_manager(tmp_path)
    ids = itertools.count(900)
    album_failed = {}

    async def send_fn(chat_id, text, mode, meta):
        # Answers the way the gateway's own send does (gateway._send_album for an album).
        sent.append((chat_id, text, mode, meta))
        tg = (meta or {}).get("telegram_chat_id")
        album = (meta or {}).get("proof_album")
        if album:
            went = ["" if n in album_failed else f"tg:{tg}:{next(ids)}" for n in range(len(album))]
            return {"id": next(w for w in went if w), "ids": went,
                    "failed": {str(n): why for n, why in album_failed.items()}}
        return {"id": f"tg:{tg}:{next(ids)}"}

    m.send_fn = send_fn
    shots = [shot(tmp_path / f"shot{n}.png") for n in range(3)]
    yield SimpleNamespace(m=m, sent=sent, shots=shots, tmp=tmp_path, album_failed=album_failed)


def send(env, files=None, **extra):
    files = files or [{"path": str(p), "caption": c} for p, c in zip(env.shots, CAPTIONS)]
    out = asyncio.run(localproof.send(env.m, {"files": files, "name": NAME, "about": "checkout redesign", **extra}))
    env.out = out
    return out


def rows_with_buttons(env):
    return [s for s in env.sent if (s[3] or {}).get("telegram_buttons")]


def the_item(env):
    return proofreview.items(env.m.store)[0]


def press(env, label):
    keys = rows_with_buttons(env)[-1][3]["telegram_buttons"]
    data = next(b["callback_data"] for r in keys for b in r if b["text"] == label)
    t = {"id": "q1", "data": data, "chat_id": OWNER, "from_id": OWNER, "chat_type": "private", "is_bot": False,
         "message_id": env.out["message_id"]}
    return asyncio.run(proofreview.tap(env.m, t))["result"]


def say(env, text, **extra):
    before = len(env.sent)
    asyncio.run(env.m.get(f"tg:{OWNER}").handle_inbound(text, "telegram", owner_meta(**extra)))
    return env.sent[before:]


def test_three_pictures_make_one_item_one_button_row_and_three_media_messages(env):
    out = send(env)
    assert out["ok"], out
    assert len(proofreview.items(env.m.store)) == 1
    # The pictures go first, together, in order, each with its caption, and carry no buttons.
    album = env.sent[0][3]
    assert [i["caption"] for i in album["proof_album"]] == CAPTIONS
    assert not album.get("telegram_buttons") and not album.get("photo_buttons")
    # Then exactly one message: the deliverable's name, and the one row.
    [(target, text, mode, meta)] = rows_with_buttons(env)
    assert (target, text, mode) == (f"tg:{OWNER}", NAME, "telegram") and env.sent[-1][3] is meta
    assert [[b["text"] for b in r] for r in meta["telegram_buttons"]] == [["Approve", "Disapprove", "Comment"]]
    item = the_item(env)
    assert item["message_id"] == out["message_id"] and item["status"] == "open"
    media = [p["message_id"] for p in item["pictures"]]
    assert len(set(media)) == 3 and all(media) and out["message_id"] not in media
    assert set(proofreview.message_ids(item)) == {*media, out["message_id"]}
    # The Outbox keeps each sent message, linked to the item.
    for _t, _x, _m, sent_meta in env.sent:
        assert sent_meta["proof_tick"] == item["id"]
    assert [p["caption"] for p in out["pictures"]] == CAPTIONS and out["buttons"] == ["Approve", "Disapprove", "Comment"]


def test_the_on_approve_line_is_the_only_other_words_on_the_button_message(env):
    send(env, on_approve="merge the checkout PR")
    [(_t, text, _m, _meta)] = rows_with_buttons(env)
    assert text == f"{NAME}\n\nOn Approve: merge the checkout PR"
    assert the_item(env)["on_approve"] == "merge the checkout PR"


def test_one_tap_settles_the_item_once_and_repeat_taps_do_nothing(env):
    send(env)
    assert press(env, "Approve") == "approved"
    assert telegram.edit_buttons.call_args.args[:2] == (OWNER, env.out["message_id"])
    assert [[b["text"] for b in r] for r in telegram.edit_buttons.call_args.args[2]] == [["Approved"]]
    assert the_item(env)["status"] == "approved" and len(the_item(env)["reviews"]) == 1
    assert press(env, "Approve") == "already"
    assert press(env, "Disapprove") == "already"
    assert the_item(env)["status"] == "approved" and len(the_item(env)["reviews"]) == 1


def test_a_reply_to_the_second_picture_is_his_comment_on_the_item(env):
    send(env)
    second = the_item(env)["pictures"][1]["message_id"]

    class Feedback:            # the reply judgment (gate/proofreview.py): this reply is feedback on the work
        async def judge_proof_feedback(self, **kw):
            return 0.95
    env.m.answer_judge = Feedback()
    out = say(env, "the card form is cut off on the right", reply_to_message_id=f"tg:{OWNER}:{second}")
    assert [t for _c, t, _m, _meta in out] == [
        "Kept with the proof; no sender is on record, so it is not delivered anywhere yet."]
    item = the_item(env)
    assert [c["text"] for c in item["comments"]] == ["the card form is cut off on the right"]
    assert [r["verdict"] for r in item["reviews"]] == ["comment"]


def test_a_single_picture_behaves_as_before(env):
    out = send(env, files=[{"path": str(env.shots[0]), "caption": CAPTIONS[0]}])
    assert out["ok"]
    [(target, text, _mode, meta)] = env.sent
    assert text == CAPTIONS[0] and meta["photo_buttons"] and meta["generated_images"]
    assert "proof_album" not in meta
    assert [[b["text"] for b in r] for r in meta["telegram_buttons"]] == [["Approve", "Disapprove", "Comment"]]
    item = the_item(env)
    assert "pictures" not in item and item["message_id"] == out["message_id"] and item["caption"] == CAPTIONS[0]


def test_a_middle_picture_that_cannot_be_used_still_yields_one_item_and_one_row(env):
    files = [{"path": str(env.shots[0]), "caption": CAPTIONS[0]},
             {"path": str(env.tmp / "missing.png"), "caption": CAPTIONS[1]},
             {"path": str(env.shots[2]), "caption": CAPTIONS[2]}]
    out = send(env, files=files)
    assert out["ok"] and len(proofreview.items(env.m.store)) == 1 and len(rows_with_buttons(env)) == 1
    assert [i["caption"] for i in env.sent[0][3]["proof_album"]] == [CAPTIONS[0], CAPTIONS[2]]
    pics = the_item(env)["pictures"]
    assert [bool(p["failed"]) for p in pics] == [False, True, False]
    assert [bool(p.get("failed")) for p in out["pictures"]] == [False, True, False]


def test_a_middle_picture_telegram_refuses_still_yields_one_item_and_one_row(env):
    env.album_failed[1] = "RuntimeError"
    out = send(env)
    assert out["ok"] and len(proofreview.items(env.m.store)) == 1 and len(rows_with_buttons(env)) == 1
    pics = the_item(env)["pictures"]
    assert [bool(p["failed"]) for p in pics] == [False, True, False]
    assert pics[0]["message_id"] and pics[2]["message_id"] and not pics[1]["message_id"]


def test_no_button_row_when_no_picture_went(env):
    files = [{"path": str(env.tmp / "a.png"), "caption": "a"}, {"path": str(env.tmp / "b.png"), "caption": "b"}]
    out = send(env, files=files)
    assert not out["ok"] and env.sent == [] and rows_with_buttons(env) == []
    assert the_item(env)["status"] == "unsent"


def test_reviews_lists_one_item_with_its_three_pictures(env):
    send(env)
    out = asyncio.run(localproof.reviews(env.m))
    assert out["ok"] and len(out["reviews"]) == 1
    listed = out["reviews"][0]
    assert listed["caption"] == NAME
    assert [p["caption"] for p in listed["pictures"]] == CAPTIONS and all(p["sent"] for p in listed["pictures"])


def test_the_review_event_lists_the_pictures(env):
    send(env)
    press(env, "Approve")
    item = the_item(env)
    review = item["reviews"][0]
    body = proofreview._body(item, review)
    assert body.startswith(f"Approved: {NAME} (3 pictures: ") and all(c in body for c in CAPTIONS)


def test_the_client_sends_several_files_in_one_call(monkeypatch, tmp_path):
    seen = {}

    def fake_post(route, payload, sock, timeout):
        seen.update(route=route, payload=payload)
        return {"ok": True, "message_id": "77", "pictures": [{"file": "b.png", "failed": "not sent"}]}

    monkeypatch.setattr(localproof, "_post", fake_post)
    rc = localproof.main([str(tmp_path / "a.png"), "first", "--more", str(tmp_path / "b.mp4"), "second",
                          "--more", str(tmp_path / "c.png"), "third", "--name", NAME, "--kind", "photo"])
    assert rc == 0 and seen["route"] == "/proof"
    files = seen["payload"]["files"]
    assert [f["caption"] for f in files] == ["first", "second", "third"]
    assert [f["kind"] for f in files] == ["photo", "", ""] and seen["payload"]["name"] == NAME
    # One file is the old call exactly.
    seen.clear()
    localproof.main([str(tmp_path / "a.png"), "only", "--kind", "photo"])
    assert "files" not in seen["payload"] and seen["payload"]["caption"] == "only"


# --- the album itself, as Telegram receives it ------------------------------------------------------

class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body, self.content = status, body, b"x"

    def json(self):
        return self._body


def test_the_album_goes_as_one_media_group_with_a_caption_each_and_no_buttons(monkeypatch, tmp_path):
    calls = []

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, data=None, files=None):
            calls.append((url.rsplit("/", 1)[-1], data, files))
            return FakeResponse(200, {"ok": True, "result": [{"message_id": 11}, {"message_id": 12},
                                                              {"message_id": 13}]})

    monkeypatch.setattr(telegram.httpx, "AsyncClient", Client)
    monkeypatch.setattr(telegram, "_intercept", lambda method, payload: None)
    items = [{"path": str(shot(tmp_path / f"{n}.png")), "kind": "photo", "caption": c} for n, c in enumerate(CAPTIONS)]
    ids, failed = asyncio.run(telegram.send_album("123", items))
    assert ids == [11, 12, 13] and failed == {}
    [(method, data, files)] = calls
    assert method == "sendMediaGroup" and "reply_markup" not in data
    media = json.loads(data["media"])
    assert [m["caption"] for m in media] == CAPTIONS and [m["type"] for m in media] == ["photo"] * 3
    assert sorted(files) == ["f0", "f1", "f2"]


def test_a_refused_album_goes_one_by_one_and_only_the_bad_one_is_lost(monkeypatch, tmp_path):
    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, data=None, files=None):
            return FakeResponse(400, {"ok": False, "description": "wrong file"})

    monkeypatch.setattr(telegram.httpx, "AsyncClient", Client)
    monkeypatch.setattr(telegram, "_intercept", lambda method, payload: None)
    one = itertools.count(20)

    async def photo(chat, path, caption=""):
        if "bad" in path:
            raise RuntimeError("telegram sendPhoto failed (400)")
        return next(one)

    monkeypatch.setattr(telegram, "send_photo", photo)
    items = [{"path": str(shot(tmp_path / n)), "kind": "photo", "caption": n} for n in ("a.png", "bad.png", "c.png")]
    ids, failed = asyncio.run(telegram.send_album("123", items))
    assert ids == [20, None, 21] and failed == {1: "telegram sendPhoto failed (400)"}


def test_dry_run_builds_the_album_and_exactly_one_row_without_sending(monkeypatch, tmp_path):
    """TELEGRAM_SHADOW: the gateway's real send path records the Bot API calls instead of making them."""
    from inkbox_claude.gateway import InkboxGateway
    monkeypatch.setenv("TELEGRAM_SHADOW", "1")
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(imagetool, "GENERATED_DIR", tmp_path / "generated")
    m, _sent = make_manager(tmp_path)
    gw = InkboxGateway.__new__(InkboxGateway)
    gw._tg_turn, gw._tg_answered = {}, {}

    async def send_fn(chat_id, text, mode, meta):
        return await InkboxGateway.send_to_contact(gw, chat_id, text, mode, meta)

    m.send_fn = send_fn
    files = [{"path": str(shot(tmp_path / f"{n}.png")), "caption": c} for n, c in enumerate(CAPTIONS)]
    out = asyncio.run(localproof.send(m, {"files": files, "name": NAME}))
    rows = [json.loads(line) for line in (tmp_path / "home" / "shadow" / "telegram.jsonl").read_text().splitlines()]
    assert [r["method"] for r in rows] == ["sendMediaGroup", "sendMessage"]
    assert [i["caption"] for i in rows[0]["payload"]["media"]] == CAPTIONS
    assert "reply_markup" not in rows[0]["payload"]
    keyboard = rows[1]["payload"]["reply_markup"]["inline_keyboard"]
    assert [[b["text"] for b in r] for r in keyboard] == [["Approve", "Disapprove", "Comment"]]
    assert rows[1]["payload"]["text"] == NAME and len(proofreview.items(m.store)) == 1

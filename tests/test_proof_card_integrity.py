"""A proof card says what was sent, and every picture goes as a picture.

* A picture outside Telegram's photo limits (a thin strip, a huge page) is fitted onto a plain canvas with
  margins, never cropped, stretched or sent as a file to download, so one bad picture never breaks the album.
  A real Telegram failure is logged with Telegram's own reason.
* Text shown to him is never cut in a way that leaves a broken sentence: the On Approve line is shown exactly as
  written, and a PR number leaves a sentence only with the bracket or the set-off phrase it sits in.

Invented captions and generated pictures only. Nothing here reaches Telegram.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import localproof, ownertext
from test_proof_deliverable import FakeResponse, shot  # noqa: F401
from test_proof_review import CAPTION, OWNER, env  # noqa: F401

SID = "0f0e0d0c-1111-4222-8333-944455556666"
SESSION = {"session_id": SID, "session": "laptop build", "host": "laptop", "agent": "worker-2"}
BS = "\\"


def strip(path, size=(3000, 60), color="#336699"):
    from PIL import Image
    Image.new("RGB", size, color).save(path)
    return path


# --- 2. a picture Telegram would refuse as a photo is fitted, not sent as a file ------------------------------

def test_a_thin_strip_is_put_on_a_canvas_whole_and_is_then_a_valid_photo(tmp_path):
    from PIL import Image
    src = strip(tmp_path / "bar.png", (3000, 60))
    fitted = telegram.fitted_photo(src)
    assert fitted is not None and fitted != src
    try:
        with Image.open(fitted) as out:
            w, h = out.size
            assert telegram.photo_fits(w, h, fitted.stat().st_size)
            assert w >= 3000 and h >= 60 * 3            # the picture is whole and not scaled (it fits as it is)
            # the picture's own pixels sit in the middle, the margins around them are plain white
            assert out.getpixel((w // 2, h // 2)) == (0x33, 0x66, 0x99)
            assert out.getpixel((2, 2)) == (255, 255, 255)
            assert out.getpixel((w // 2, 2)) == (255, 255, 255)
    finally:
        fitted.unlink()
    assert src.exists()


@pytest.mark.slow
def test_a_tall_strip_and_a_huge_page_are_fitted_and_the_huge_one_is_scaled_down(tmp_path):
    from PIL import Image
    tall = telegram.fitted_photo(strip(tmp_path / "tall.png", (50, 1500)))
    huge = telegram.fitted_photo(strip(tmp_path / "huge.png", (7000, 6000)))
    try:
        for fitted in (tall, huge):
            with Image.open(fitted) as out:
                assert telegram.photo_fits(out.width, out.height, fitted.stat().st_size), out.size
        with Image.open(huge) as out:
            assert out.width + out.height <= telegram.PHOTO_SUM_MAX
    finally:
        tall.unlink()
        huge.unlink()


def test_a_picture_inside_the_limits_goes_as_it_is(tmp_path):
    assert telegram.fitted_photo(strip(tmp_path / "ok.png", (1200, 800))) is None
    assert telegram.fitted_photo(tmp_path / "not-a-picture.txt") is None


class _Recorder:
    """A stand-in for httpx.AsyncClient that records each Bot API call and answers from a script."""

    def __init__(self, answers):
        self.calls, self.answers = [], list(answers)

    def client(self):
        rec = self

        class Client:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, data=None, files=None, json=None):
                rec.calls.append((url.rsplit("/", 1)[-1], data, files))
                return rec.answers.pop(0) if len(rec.answers) > 1 else rec.answers[0]

        return Client


def _wire(monkeypatch, answers):
    rec = _Recorder(answers)
    monkeypatch.setattr(telegram.httpx, "AsyncClient", rec.client())
    monkeypatch.setattr(telegram, "_intercept", lambda method, payload: None)
    monkeypatch.setattr(telegram, "token", lambda: "TOKEN")
    return rec


def test_a_thin_strip_in_an_album_goes_fitted_inside_the_same_album(monkeypatch, tmp_path):
    from PIL import Image
    rec = _wire(monkeypatch, [FakeResponse(200, {"ok": True, "result": [{"message_id": n} for n in (1, 2, 3)]})])
    items = [{"path": str(shot(tmp_path / "a.png")), "kind": "photo", "caption": "one"},
             {"path": str(strip(tmp_path / "bar.png")), "kind": "photo", "caption": "toolbar"},
             {"path": str(shot(tmp_path / "c.png")), "kind": "photo", "caption": "three"}]
    ids, failed = asyncio.run(telegram.send_album("123", items))
    assert ids == [1, 2, 3] and failed == {}
    assert [c[0] for c in rec.calls] == ["sendMediaGroup"]                 # one album, no file, no singles
    sent = Image.open(io.BytesIO(rec.calls[0][2]["f1"][1]))
    assert telegram.photo_fits(sent.width, sent.height, len(rec.calls[0][2]["f1"][1]))
    assert Image.open(io.BytesIO(rec.calls[0][2]["f0"][1])).size == (40, 30)   # the others untouched


def test_the_temporary_fitted_file_is_removed_after_the_send(monkeypatch, tmp_path):
    made = []
    real = telegram.fitted_photo

    def spy(path):
        out = real(path)
        if out is not None:
            made.append(out)
        return out

    monkeypatch.setattr(telegram, "fitted_photo", spy)
    _wire(monkeypatch, [FakeResponse(200, {"ok": True, "result": {"message_id": 5}})])
    assert asyncio.run(telegram.send_photo("123", str(strip(tmp_path / "bar.png")), caption="toolbar")) == 5
    assert len(made) == 1 and not made[0].exists()


def test_a_picture_telegram_refuses_is_never_sent_as_a_file_and_the_reason_is_logged(monkeypatch, tmp_path, caplog):
    rec = _wire(monkeypatch, [FakeResponse(400, {"ok": False, "description": "Bad Request: PHOTO_INVALID_DIMENSIONS"}),
                              FakeResponse(200, {"ok": True, "result": {"message_id": 9}})])
    with caplog.at_level(logging.WARNING, logger="inkbox_claude.telegram"):
        with pytest.raises(RuntimeError, match="PHOTO_INVALID_DIMENSIONS"):
            asyncio.run(telegram.send_photo("123", str(shot(tmp_path / "a.png")), caption="x"))
    assert [c[0] for c in rec.calls] == ["sendPhoto"]
    assert "PHOTO_INVALID_DIMENSIONS" in caplog.text and "TOKEN" not in caplog.text


def test_a_refused_album_logs_telegrams_reason_and_the_singles_carry_the_reason_when_they_fail(monkeypatch, tmp_path, caplog):
    _wire(monkeypatch, [FakeResponse(400, {"ok": False, "description": "Bad Request: wrong file identifier"})])

    async def photo(chat, path, caption=""):
        if "bad" in path:
            raise RuntimeError("telegram sendPhoto failed (400): PHOTO_SAVE_FILE_INVALID")
        return 20

    monkeypatch.setattr(telegram, "send_photo", photo)
    items = [{"path": str(shot(tmp_path / n)), "kind": "photo", "caption": n} for n in ("a.png", "bad.png")]
    with caplog.at_level(logging.WARNING, logger="inkbox_claude.telegram"):
        ids, failed = asyncio.run(telegram.send_album("123", items))
    assert ids == [20, None] and failed == {1: "telegram sendPhoto failed (400): PHOTO_SAVE_FILE_INVALID"}
    assert "sendMediaGroup answered 400: Bad Request: wrong file identifier" in caplog.text
    assert "TOKEN" not in caplog.text


def test_a_document_is_never_named_with_a_hash(tmp_path):
    from pathlib import Path
    hashed = Path(tmp_path / ("a1b2c3d4e5f60718293a4b5c6d7e8f90" + ".pdf"))
    assert telegram._document_name(hashed, "Quarterly report: draft 2") == "Quarterly-report-draft-2.pdf"
    assert telegram._document_name(Path("report-final.pdf"), "anything") == "report-final.pdf"
    assert telegram._document_name(hashed, "") == hashed.name


# --- 3. words are never deleted out of a sentence ----------------------------------------------------------

SHAPES = [
    # a reference between a verb and "and": part of the sentence, left in place
    ("Then merge PR #935 and backend PR #1101, then deploy", "Then merge PR #935 and backend PR #1101, then deploy"),
    ("Please check #12 and report back", "Please check #12 and report back"),
    # a reference at the end of a sentence
    ("I merged PR #12.", "I merged PR #12."),
    ("The export is live, PR #12.", "The export is live."),
    ("The export is live - #12.", "The export is live."),
    # a reference inside brackets: the whole bracket goes, never the number alone
    ("The export (PR #12 merged today) is live.", "The export is live."),
    ("The export (merged in #12 this morning) is live.", "The export is live."),
    ("The export (PR #12) is live.", "The export is live."),
    ("The export (merged, PR #12) is live.", "The export (merged) is live."),
    # two references joined by "and"
    ("Fixed (PR #12 and PR #13) and live", "Fixed and live"),
    ("See #12 and #13 for the detail", "See #12 and #13 for the detail"),
    # a marker leading a line
    ("#12 - tidy the board", "tidy the board"),
    # the caption shape that lost words
    ("Panel redesign PR #935 (+ backend #1101 and the migration) is in", "Panel redesign PR #935 is in"),
]


@pytest.mark.parametrize("said, reads", SHAPES)
def test_a_reference_leaves_a_sentence_only_with_its_bracket_or_set_off_phrase(said, reads):
    assert ownertext.strip_ids(said) == reads


def test_the_on_approve_line_is_shown_exactly_as_the_sender_wrote_it():
    said = "On Approve: merge PR #935 and backend PR #1101, then deploy"
    assert ownertext.strip_ids(f"Panel redesign\n\n{said}") == f"Panel redesign\n\n{said}"
    assert ownertext.scrub(f"Panel redesign\n\n{said}").endswith(said)
    # the words around it are still tidied
    assert ownertext.strip_ids(f"Fixed (PR #7) today\n\n{said}\nDone (#8)") == f"Fixed today\n\n{said}\nDone"


def test_the_card_that_goes_out_keeps_the_on_approve_words_whole(env):
    said = "merge PR #935 and backend PR #1101, then deploy"
    out = asyncio.run(localproof.accept(env.m, {"path": str(env.shot), "caption": "Panel redesign, PR #935 (live soon)",
                                                "about": "the panel redesign, answering a comment", "from": SESSION,
                                                "on_approve": said}))
    assert out["ok"]
    card = env.sent[-1][1]
    assert f"On Approve: {said}" in card.splitlines()
    assert "(live soon)" not in card or "PR #935" in card

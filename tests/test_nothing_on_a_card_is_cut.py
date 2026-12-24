"""Nothing on a card is cut off (2026-12-23: a card's brief ended "for the harbour map code…"). A long original, reply or
brief is whole; a card too long for one message goes on over several, in order, its buttons on the last. Invented
people and addresses."""
import pytest

from inkbox_claude.gate import cardspec, prepare, readycard
from tests.test_a_card_he_can_read import Phone, phone  # noqa: F401
from tests.test_askcard import cards  # noqa: F401
from tests.test_card_spec import RESPONSE, spec_data
from tests.test_one_task_a_card import MAIL, WORK, arrives
from tests.test_prepare import manager  # noqa: F401

LONG = "\n\n".join(f"Point {n}: the harbour map needs its own layer for buoys, with the depth beside each one and the date it "
                   "was last checked by the club." for n in range(60))


def whole(texts):
    return " ".join(" ".join(texts).split())


def test_a_long_brief_and_a_long_reply_are_whole_with_the_buttons_on_the_last_message(phone):  # noqa: F811
    mail = {**MAIL, "args": {**MAIL["args"], "body": "Hi Riley,\n\n" + LONG + "\n\nBest,\nAlex"}}
    work = {**WORK, "args": {**WORK["args"], "brief": LONG}}
    arrives(phone.m, [mail, work], action="Set up an empty repository for the harbour map")
    said, rows = phone.texts(), [r for _t, r in phone.shown.values()]
    assert "…" not in whole(said) and "..." not in whole(said)
    assert whole(said).count(" ".join(LONG.split())) == 1       # the reply's words; the brief's are behind More
    starts = [n for n, t in enumerate(said) if t.startswith("Suggested task: ")]
    assert len(starts) == 2
    for first, last in ((starts[0], starts[1] - 1), (starts[1], len(said) - 1)):
        assert (last > first) == (first == starts[0]) and not any(rows[first:last]) and rows[last]
        assert all(len(t) <= 4096 for t in said[first:last + 1])


def test_a_long_original_is_whole_and_ends_with_its_link():
    orig = {**spec_data()["original"], "body": LONG}
    text, markup = cardspec.email_card(spec_data(original=orig, link="https://mail.example.com/x"))
    shown = cardspec._visible(text)
    assert " ".join(LONG.split()) in " ".join(shown.split()) and "…" not in shown
    assert "Link: " + cardspec.OPEN_EMAIL in shown and RESPONSE["body"] in shown
    assert cardspec.validate("email ready", text, markup, []) == [cardspec.TOO_LONG]
    assert len(cardspec.continued(text)) > 1


@pytest.mark.parametrize("tool,args,said", [
    ("mcp__host__start_agent", {"repo": "club-org/harbour-map", "brief": LONG}, LONG),
    ("mcp__example-site__update_page", {"page": "Harbour", "text": LONG}, LONG)])
def test_what_a_write_would_do_is_said_whole(phone, tool, args, said):  # noqa: F811
    req = arrives(phone.m, [MAIL, {**WORK, "tool": tool, "args": args}], action="Change the harbour page")
    child = phone.m.store.get_request([i for i in req.status["prepare"]["family"] if i != req.id][0])
    rest, _rows, opened, _under = readycard.render(child, child.id, "telegram", phone.m)
    text = cardspec._visible(opened if tool == WORK["tool"] else rest)          # an agent's brief is behind More
    assert " ".join(said.split()) in " ".join(text.split()) and "…" not in text
    assert prepare.holds_of(child.status["prepare"])


def test_a_card_split_over_messages_loses_no_word():
    text = "Header\n\n" + "\n\n".join(["one two three. " * 60, "four five six\n" * 300, "seven " * 1500])
    parts = cardspec.continued(text)
    assert len(parts) > 2 and whole(parts) == whole([text])

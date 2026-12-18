"""A card never goes to Telegram longer than one message can be.

The miss: a card built too long was sent as it was (cards are never split), Telegram refused the whole
message with "message is too long", and the card went out on the fallback channel instead.
"""
from inkbox_claude import telegram
from inkbox_claude.telegram import BOLD, CARD_FIT, QUOTE_END, QUOTE_START, chunks, fit_card, is_card, visible


def _card(*parts):
    return "\n\n".join(parts)


HEAD = BOLD[0] + "Summary for the supplier deal is ready" + BOLD[1]


def test_a_card_that_fits_is_untouched():
    card = _card(HEAD, "A short result.", "1. Read the note")
    assert fit_card(card) == card and chunks(card) == [card]


def test_a_long_quote_is_cut_first_and_the_rest_stays_whole():
    quote = QUOTE_START + ("An original line of the note. " * 300) + QUOTE_END
    card = _card(HEAD, quote, "The result, which matters most.", "1. Read the note")
    assert telegram._u16(visible(card)) > CARD_FIT
    fitted = fit_card(card)
    assert is_card(fitted) and telegram._u16(visible(fitted)) <= CARD_FIT
    assert "The result, which matters most." in fitted and "1. Read the note" in fitted
    assert fitted.count(QUOTE_START) == fitted.count(QUOTE_END) == 1
    assert chunks(card) == [fitted]


def test_long_paragraphs_are_left_off_at_a_paragraph_end():
    body = [f"Paragraph {n}. " + "Words that carry the point. " * 20 for n in range(1, 20)]
    card = _card(HEAD, *body)
    fitted = fit_card(card)
    assert is_card(fitted) and telegram._u16(visible(fitted)) <= CARD_FIT
    assert fitted.endswith("\n\n…") and "Paragraph 1." in fitted and "Paragraph 19." not in fitted
    last = visible(fitted)[:-3].rstrip().split("\n\n")[-1]
    assert last.endswith("carry the point.")                    # the last shown paragraph is whole
    assert fitted.count(BOLD[0]) == fitted.count(BOLD[1]) == 1


def test_one_enormous_paragraph_shows_its_opening_as_plain_words():
    card = HEAD + "\n\n" + BOLD[0] + ("One enormous marked span. " * 400) + BOLD[1]
    fitted = fit_card(card)
    assert is_card(fitted) and telegram._u16(visible(fitted)) <= CARD_FIT
    assert fitted.startswith(HEAD) and fitted.count(BOLD[0]) == fitted.count(BOLD[1]) == 1
    assert "One enormous marked span. One enormous marked span." in fitted and fitted.endswith("…")
    assert telegram._u16(visible(fitted)) > CARD_FIT - 200           # the room is used, not thrown away


def test_marks_that_cannot_be_kept_whole_give_plain_words_that_fit():
    # One marked span runs across the paragraph that has to go: the marks cannot stay balanced.
    card = BOLD[0] + "A heading that never closes\n\n" + ("Words of the body. " * 400) + BOLD[1]
    fitted = fit_card(card)
    assert not is_card(fitted) and telegram._u16(fitted) <= CARD_FIT
    parts = chunks(card)
    assert parts and all(telegram._u16(visible(p)) <= telegram.MAX_LENGTH for p in parts)


def test_no_card_part_is_ever_longer_than_one_message():
    for filler in ("word " * 2000, "строка текста " * 900, "x" * 9000):
        card = _card(HEAD, filler, "1. Read the note")
        for part in chunks(card):
            assert telegram._u16(visible(part)) <= telegram.MAX_LENGTH

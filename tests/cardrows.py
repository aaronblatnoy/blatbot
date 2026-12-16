"""Buttons as data (gate/cardcontract.py), laid out the way the renderer lays them out under a message."""
from inkbox_claude.gate import cardcontract


def rows(buttons):
    """The keyboard a NOTICE card of these buttons shows at rest, as Telegram gets it."""
    return cardcontract.render(cardcontract.notice(buttons or [])).keyboard


def meta(buttons, **extra):
    """An Outbox row's meta holding these buttons under a message, as the code stores it."""
    return cardcontract.attach(dict(extra), buttons or [])

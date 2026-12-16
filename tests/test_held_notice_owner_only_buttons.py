"""The held notice ("Held till ... usage limit") carries Run now / Drop, which only the owner may tap.
2026-12-14: someone asking in a group about held work was shown those buttons in the group. They now go
only on the owner's own direct chat; a group, or anyone else, gets the line alone."""
from pathlib import Path

from inkbox_claude.gate import limithold, manager


class _Session:
    def __init__(self, owner, group):
        self._owner, self._group = owner, group

    def is_approver(self):
        return self._owner

    def in_group(self):
        return self._group


def _meta(owner, group):
    return manager.GateSession._held_notice_meta(_Session(owner, group))


def test_buttons_only_in_the_owners_own_direct_chat():
    from inkbox_claude.gate import cardcontract
    assert cardcontract.card_of(_meta(True, False)).buttons == limithold.buttons()
    assert _meta(True, True) == {}            # the owner, but in a group: others see that chat
    assert _meta(False, False) == {}          # someone else's direct chat
    assert _meta(False, True) == {}           # someone else in a group


def test_no_held_notice_attaches_the_buttons_directly():
    source = Path(manager.__file__).read_text()
    assert 'extra_meta={"telegram_buttons": limithold.buttons()}' not in source
    assert source.count("self._held_notice_meta()") == 3

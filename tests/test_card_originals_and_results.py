"""An invite's email on a card is its facts as labelled lines; a rewritten link is the address it leads to; a result
says once what stopped it; a result card carries no steps."""
from inkbox_claude.gate import emailcard, hosttools, mailquote

WRAPPED = ("https://urldefense.proofpoint.com/v2/url?u=https-3A__meet.google.com_abc-2Ddefg-2Dhij-3Fhs-3D224"
           "&d=DwIGaQ&c=xx-IQ&r=yy&m=zz&s=ww&e=")
INVITE = f"""Quarterly review: Sam, Dana
Thursday Jan 7, 2027 \u22c5 6pm \u2013 6:20pm
Eastern Time - New York

Join with Google Meet
{WRAPPED}

Join by phone
(US) +1 555-010-0199
PIN: 123456789

More phone numbers
https://urldefense.proofpoint.com/v2/url?u=https-3A__tel.meet_abc&d=x&e=

Bring the numbers for the quarter.

Organizer
Acme Club
club@example.com

Guests
sam@example.com
dana@example.com
View all guest info
https://calendar.google.com/calendar/event?action=VIEW

Reply for sam@example.com and view more details
https://calendar.google.com/calendar/event?action=VIEW
Your attendance is optional.

~~//~~
Invitation from Google Calendar: https://calendar.google.com/calendar/

You are receiving this email because you are subscribed to calendar
notifications.

Forwarding this invitation could allow any recipient to send a response to
the organizer.
"""


def test_a_rewritten_link_is_the_address_it_leads_to():
    assert mailquote.unwrap_links(f"see {WRAPPED} now") == "see https://meet.google.com/abc-defg-hij now"
    assert mailquote.unwrap_links("https://urldefense.com/v3/__https://example.com/a__;!!abc$") == "https://example.com/a"
    safe = "https://nam01.safelinks.protection.outlook.com/?url=https%3A%2F%2Fexample.com%2Fb&data=05"
    assert mailquote.unwrap_links(safe) == "https://example.com/b"
    assert WRAPPED not in mailquote.clean_body(f"Hello,\n\nThe page: {WRAPPED}\n")


def test_an_invite_is_its_facts_as_labelled_lines():
    shown, folded = emailcard.body_text(INVITE)
    assert not folded
    assert shown.split("\n") == [
        "When: Thursday Jan 7, 2027 \u22c5 6pm \u2013 6:20pm, Eastern Time - New York",
        "Join: https://meet.google.com/abc-defg-hij",
        "Note: Bring the numbers for the quarter.",
        "Organizer: Acme Club",
        "Guests: sam@example.com, dana@example.com"]


def test_an_ordinary_email_is_not_read_as_an_invite():
    assert mailquote.invite_text("Hi Sam,\n\nCan you send the file?\n\nThanks,\nDana") == ""
    assert emailcard.body_text("Hi Sam,\n\nCan you send the file?")[0] == "Hi Sam,\n\nCan you send the file?"


def test_a_result_says_once_what_stopped_it():
    slop = ("The tool was not installed by this task. I could not open the file, so I have not checked it.\n"
            "I found no finished files. Its checks were blocked.")
    assert hosttools.result_problems(slop)
    good = ("Sam needs the tool running before Monday at 4 PM.\n\nFound: the file covers the install.\n"
            "Blocked: this task cannot reach the server; a code session can install it.")
    assert hosttools.result_problems(good) == []

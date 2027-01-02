"""A calendar invites card shows the event it invites to, in its own lines, never the calendars email around it."""
from inkbox_claude.gate import cardspec, mailquote

BODY = """Onboarding call
Thursday Jan 7, 2027 \u22c5 6pm \u2013 6:20pm
Eastern Time - New York

Welcome call for Sam.

Join with Google Meet
https://meet.google.com/abc-defg-hij

Organizer
Acme Club

Guests
sam@example.com
dana@example.com
View all guest info

Invitation from Google Calendar
You are receiving this email because you are an attendee of this event.
"""


def test_the_title_is_the_events_own():
    assert mailquote.invite_title("Invitation: Onboarding call @ Thu Jan 7, 2027 6pm - 6:20pm (EST) (dana@example.com)") \
        == "Onboarding call"
    assert mailquote.invite_title("Lunch on Friday") == "Lunch on Friday"


def test_an_invite_is_its_own_kind_of_original():
    msg = {"from": [{"name": "Acme Club", "email": "club@example.com"}], "to": [{"email": "dana@example.com"}],
           "subject": "Invitation: Onboarding call @ Thu Jan 7, 2027 6pm - 6:20pm (EST) (dana@example.com)",
           "date": "2027-01-01T18:47:00-05:00", "body": BODY}
    orig = cardspec.original_of("gmail", {}, {"of": "email", "email": msg}, {})
    assert orig["kind"] == "invite" and orig["body"] == ""
    lines = dict(orig["lines"])
    assert lines["Event"] == "Onboarding call"
    assert lines["When"] == "Thursday Jan 7, 2027 \u22c5 6pm to 6:20pm, Eastern Time - New York"
    assert lines["Join"] == "https://meet.google.com/abc-defg-hij"
    assert lines["Guests"] == "sam@example.com, dana@example.com"
    assert "Subject" not in lines and "To" not in lines
    block = cardspec.original_block(orig)
    assert block.count("Onboarding call") == 1 and "Original invite" in block


def test_an_ordinary_email_stays_an_email():
    msg = {"from": [{"name": "Sam", "email": "sam@example.com"}], "to": [{"email": "dana@example.com"}],
           "subject": "Lunch", "date": "2027-01-01T18:47:00-05:00", "body": "Are you free Friday?"}
    orig = cardspec.original_of("gmail", {}, {"of": "email", "email": msg}, {})
    assert orig["kind"] == "email" and dict(orig["lines"])["Subject"] == "Lunch"

from inkbox_claude import telegram


def _spans(text):
    units = text.encode("utf-16-le")
    return [units[e["offset"] * 2:(e["offset"] + e["length"]) * 2].decode("utf-16-le") for e in telegram.file_entities(text)]


def test_file_names_are_code_urls_and_domains_are_not():
    text = "see startup/2026-11-24-alex-berd-call-debrief.md and run.py, also https://example.com/a/b.md or example.com"
    assert _spans(text) == ["startup/2026-11-24-alex-berd-call-debrief.md", "run.py"]


def test_offsets_count_utf16_units():
    text = "\U0001F600 notes.md"
    assert _spans(text) == ["notes.md"]

"""Everything Blatbot sends on Telegram is formatted, never raw Markdown (2026-12-10): headers and
lists render as formatting, never as raw marks."""

from __future__ import annotations

import asyncio

import pytest

from inkbox_claude import telegram, tgformat

FIXTURE = """# Weekly summary

Here is **bold**, *italic*, __also bold__, _also italic_, ~~gone~~ and `code_snake_case`.
Specials: my_file_name.py, 5 * 3 = 15, a_b_c, (parens) [brackets] {braces} ~tilde~ + - = | . ! #hashtag > not a quote

## Lists
- first item with a [link](https://example.com/a_b?x=1)
- second item
  - nested item
    - deeper item
* star bullet
1. **Pick a date.** Then send the invite.
2. Second step

> a short quote

> line one of a long quote
> line two
> line three
> line four

---

| Name | Status | Due |
|------|--------|-----|
| Bram | open | Wed |
| Luke | done | Thu |

```python
def f(x):
    return x * 2  # **kept as code**
```

### End <b>tag bold</b> and <i>tag italic</i>
"""


def _outside_code(plain, ents):
    """The text with code and pre ranges blanked out (markup inside code is literal on purpose)."""
    units = list(plain.encode("utf-16-le"))
    for e in ents:
        if e["type"] in ("code", "pre"):
            for k in range(2 * e["offset"], 2 * (e["offset"] + e["length"])):
                units[k] = 0x20 if k % 2 == 0 else 0
    return bytes(units).decode("utf-16-le")


def _seg(plain, e):
    return plain.encode("utf-16-le")[2 * e["offset"]: 2 * (e["offset"] + e["length"])].decode("utf-16-le")


def test_no_literal_markup_reaches_him():
    plain, ents = tgformat.format_text(FIXTURE)
    text = _outside_code(plain, ents)
    for mark in ("**", "__", "`", "```", "~~", "<b>", "</i>"):
        assert mark not in text, mark
    assert not any(line.lstrip().startswith(("#", "- ", "* ", "+ ", "> ", "|")) for line in text.splitlines())
    assert "#hashtag" in text and "5 * 3 = 15" in text and "my_file_name.py" in text and "a_b_c" in text


def test_each_construct_becomes_its_entity():
    plain, ents = tgformat.format_text(FIXTURE)
    got = {(e["type"], _seg(plain, e)) for e in ents}
    for want in [("bold", "Weekly summary"), ("bold", "bold"), ("italic", "italic"), ("bold", "also bold"),
                 ("italic", "also italic"), ("strikethrough", "gone"), ("code", "code_snake_case"),
                 ("bold", "Lists"), ("bold", "Pick a date."),
                 ("bold", "tag bold"), ("italic", "tag italic")]:
        assert want in got, want
    link = next(e for e in ents if e["type"] == "text_link")
    assert _seg(plain, link) == "link" and link["url"] == "https://example.com/a_b?x=1"
    # A quote's words stay, as plain lines: no quoted or collapsible block is ever sent (2026-12-18).
    assert not any("blockquote" in e["type"] for e in ents)
    assert "a short quote" in plain and "line one" in plain
    pre = [e for e in ents if e["type"] == "pre"]
    assert any(e.get("language") == "python" and "return x * 2" in _seg(plain, e) for e in pre)
    assert any(_seg(plain, e).startswith("Name  Status  Due\nBram  open    Wed") for e in pre)
    assert "• first item" in plain and "    ◦ nested item" in plain and "1. Pick a date." in plain
    assert "Weekly summary\n\nHere is bold" in plain                       # a header gets a blank line after it
    assert "\n\n\n" not in plain


def test_offsets_are_utf16_and_entities_stay_inside_the_text():
    plain, ents = tgformat.format_text("**café ☕ 😀 ok** and *done*")
    assert plain == "café ☕ 😀 ok and done"
    total = len(plain.encode("utf-16-le")) // 2
    assert all(0 <= e["offset"] and e["offset"] + e["length"] <= total for e in ents)
    assert _seg(plain, ents[0]) == "café ☕ 😀 ok"


def test_a_wide_table_goes_one_line_per_row():
    md = "| Fund | Manager | Assets | Next review |\n|---|---|---|---|\n| Ohio Police | Acme Capital | 1.2bn | March |"
    plain, ents = tgformat.format_text(md)
    assert plain == "Ohio Police: Manager: Acme Capital, Assets: 1.2bn, Next review: March"
    assert not any(e["type"] == "pre" for e in ents)


def test_long_messages_split_on_paragraphs_never_inside_code():
    block = "```\n" + "\n".join(f"line {n}" for n in range(300)) + "\n```"
    text = "\n\n".join(["intro paragraph " * 20, block, "outro " * 50] * 3)
    parts = tgformat.split(text, limit=3800)
    assert len(parts) > 1 and all(len(p) <= 3800 for p in parts)
    for p in parts:
        assert p.count("```") % 2 == 0


def test_send_falls_back_to_clean_plain_text(monkeypatch):
    calls = []

    async def fake_call(method, payload, timeout=20.0):
        calls.append(dict(payload))
        if "entities" in payload:
            raise RuntimeError("Bad Request: can't parse entities")
        return {"message_id": 5}
    monkeypatch.setattr(telegram, "_call", fake_call)
    asyncio.run(telegram.send_message("1", "# Title\n\n**bold** and `x`"))
    assert calls[-1]["text"] == "Title\n\nbold and x" and "entities" not in calls[-1]
    assert "parse_mode" not in calls[0]


def test_exact_words_are_sent_as_written(monkeypatch):
    calls = []

    async def fake_call(method, payload, timeout=20.0):
        calls.append(dict(payload))
        return {"message_id": 5}
    monkeypatch.setattr(telegram, "_call", fake_call)
    asyncio.run(telegram.send_message("1", "use *args and **kwargs", markdown=False))
    assert calls[-1]["text"] == "use *args and **kwargs"


def test_escaped_formatting_tags_format_instead_of_showing():
    """2026-12-15: an answer reached Telegram as "<b>Project completion</b>" in literal text."""
    from inkbox_claude import tgformat
    plain, ents = tgformat.format_text("&lt;b&gt;Project completion&lt;/b&gt;\n\nThe only form is the &lt;b&gt;PM Feedback Form&lt;/b&gt;, due &lt;i&gt;Dec 16&lt;/i&gt;.")
    assert "<b>" not in plain and "&lt;" not in plain
    assert plain.startswith("Project completion")
    bold = [plain[e["offset"]:e["offset"] + e["length"]] for e in ents if e["type"] == "bold"]
    italic = [plain[e["offset"]:e["offset"] + e["length"]] for e in ents if e["type"] == "italic"]
    assert "Project completion" in bold and "PM Feedback Form" in bold and "Dec 16" in italic


def test_other_escaped_text_stays_as_written():
    """Only the formatting tags are read as tags; any other escaped text keeps its characters."""
    from inkbox_claude import tgformat
    plain, _ = tgformat.format_text("Use a &lt;div&gt; here and 3 &lt; 5.")
    assert "<div>" in plain and "3 < 5" in plain

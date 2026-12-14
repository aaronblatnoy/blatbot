"""Numbers a Google Docs tool takes in a unit a model gets wrong, refused before the call runs.

Every Google connection the bot has (the same Workspace server under several names) styles a
paragraph with `line_spacing` as a MULTIPLE of single spacing: 1 is single, 1.15, 1.5, 2 is double.
The server multiplies it by 100 for the Docs API, whose own field is a percent. A run that passes
100 meaning "100 percent" gets one hundred times single spacing: one line on each page, a short
document turned into dozens of nearly blank pages (2026-12-13). The tool's reply said "line spacing: 100.0x"
and the run did not notice.

Matched on the tool, never on one connection's name: `update_paragraph_style` and the
`update_paragraph_style` / `update_document_style` operations of `batch_update_doc`, on any server.

The other numbers these tools take, and why only some are guarded (a wrong unit must destroy the
document, not just look a little off):
- line_spacing: a multiple; a percent (100, 115, 150, 200) puts one line on a page. GUARDED: outside
  0.5 to 4 is refused.
- page_width / page_height (update_document_style): points; inches or centimetres (8.5, 11, 21)
  make a page a few points wide. GUARDED: under 72 points (one inch) or over 2000 is refused.
- margin_top / _bottom / _left / _right (update_document_style): points; twips or EMUs (1440) leave
  no room for text. GUARDED: over 288 points (four inches) is refused. Inches given as points
  (a margin of 1) only make a margin thin: not guarded.
- indent_start / indent_end / indent_first_line: points; twips (720) push the text off the page.
  GUARDED: over 360 points (five inches) is refused. A half inch given as 0.5 is harmless.
- space_above / space_below, font_size, border widths, image width and height: points, and models
  give them in points; a wrong value looks odd but leaves the document readable. Not guarded.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

PARAGRAPH_TOOL = "update_paragraph_style"
BATCH_TOOL = "batch_update_doc"
TOOLS = (PARAGRAPH_TOOL, BATCH_TOOL)

LINE_SPACING_MIN, LINE_SPACING_MAX = 0.5, 4.0
PAGE_MIN_PT, PAGE_MAX_PT = 72.0, 2000.0
MARGIN_MAX_PT = 288.0
INDENT_MAX_PT = 360.0

UNIT_WORDS = (
    "line_spacing is a multiple of single spacing, not a percent: 1 is single, 1.15, 1.5, 2 is double. "
    "Indents, space above and below, margins, page width and height and font size are in points "
    "(72 points to an inch)."
)

_MARGINS = ("margin_top", "margin_bottom", "margin_left", "margin_right", "margin_header", "margin_footer")
_INDENTS = ("indent_start", "indent_end", "indent_first_line")


def is_docs_tool(name: str) -> bool:
    """A Google Docs styling tool on any connection (mcp__<any server>__<tool>)."""
    parts = str(name or "").split("__")
    return len(parts) >= 3 and parts[0] == "mcp" and parts[-1] in TOOLS


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt(x: float) -> str:
    return f"{x:g}"


def _problems(style: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    ls = _num(style.get("line_spacing"))
    if ls is not None and not (LINE_SPACING_MIN <= ls <= LINE_SPACING_MAX):
        hint = (f" {_fmt(ls)} would be {_fmt(ls)} times single spacing: one line on each page." if ls > LINE_SPACING_MAX
                else f" {_fmt(ls)} would put the lines on top of each other.")
        if ls >= 50:
            hint += f" If you meant {_fmt(ls)} percent, pass {_fmt(ls / 100)}."
        out.append(f"line_spacing {_fmt(ls)} is not a spacing a document uses. line_spacing is a multiple of "
                   f"single spacing, not a percent: pass 1 for single, 1.15, 1.5, or 2 for double.{hint}")
    for key in ("page_width", "page_height"):
        v = _num(style.get(key))
        if v is not None and not (PAGE_MIN_PT <= v <= PAGE_MAX_PT):
            out.append(f"{key} {_fmt(v)} is in points (72 to an inch): a US Letter page is 612 by 792, A4 is "
                       f"595 by 842. {_fmt(v)} points would make the page unusable.")
    for key in _MARGINS:
        v = _num(style.get(key))
        if v is not None and v > MARGIN_MAX_PT:
            out.append(f"{key} {_fmt(v)} is in points (72 to an inch): a one inch margin is 72. {_fmt(v)} points "
                       "leaves no room for the text.")
    for key in _INDENTS:
        v = _num(style.get(key))
        if v is not None and v > INDENT_MAX_PT:
            out.append(f"{key} {_fmt(v)} is in points (72 to an inch): a half inch indent is 36. {_fmt(v)} points "
                       "pushes the text off the page.")
    return out


def _styles(name: str, args: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    short = str(name).split("__")[-1]
    if short == PARAGRAPH_TOOL:
        yield args
        return
    ops = args.get("operations") or args.get("requests") or []
    if isinstance(ops, str):
        import json
        try:
            ops = json.loads(ops)
        except ValueError:
            ops = []
    for op in ops if isinstance(ops, list) else []:
        if isinstance(op, dict):
            yield op


def refusal(name: str, args: Optional[Dict[str, Any]]) -> str:
    """Why this Docs call is refused before it runs, or "" when its numbers are sane."""
    if not is_docs_tool(name):
        return ""
    problems: List[str] = []
    for style in _styles(name, dict(args or {})):
        for p in _problems(style):
            if p not in problems:
                problems.append(p)
    if not problems:
        return ""
    return ("Refused before it ran, nothing in the document changed: " + " ".join(problems)
            + " Make the call again with the corrected number.")

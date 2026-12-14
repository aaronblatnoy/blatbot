"""A document a run made is looked at before the run tells anyone about it.

2026-12-13: a run described an exported PDF from what it meant to make, without opening it, and the
page count it gave was wrong (a line spacing of 100 times single, see docunits.py).

What is covered (made in this request, through any Google Workspace connection, matched on the
tool, never on one connection's name):
- a Google Doc exported to PDF (export_doc_to_pdf): the PDF in Drive;
- a Google Doc the run created (create_doc, import_to_google_doc) and a deck it imported
  (import_to_google_slides): looked at as Drive exports them to PDF;
- an edit to a document this run made (batch_update_doc and the other Docs edits) means it has to be
  looked at again.
Not covered: a page made with make_page, a sheet, a file fetched from the Mac and attached with
send_message files, edits to a document the run did not make in this request.

How it holds, in code rather than in the prompt alone:
1. The executor's PostToolUse hook hands every successful call here (note_result), which records
   what was made: the connection, the Drive file id and the account it was made with.
2. look_at_made_file (a host tool) fetches the file through the connection that made it and
   measures it with the bot's own file reader (the team instance's deploy script, the reader that reads
   photos and PDFs people send): the number of pages, the words on each, which pages are blank or
   nearly blank, and the pages themselves as images the model sees. It reads only a file this run
   made in this request.
3. send_message (outcomes.py) and the end of the run (the executor's Stop hook) ask check_message
   before a message about a made document goes out: not looked at yet, it is sent back once with
   what to do; looked at and the look found blank or nearly blank pages, a page count the message
   contradicts, or more pages than the limit the request or the directions state, it is sent back
   with the measured facts. A message that says the measured facts (the real page count, that pages
   are blank) is never held: telling the truth about a broken file always goes through.
"""

from __future__ import annotations

import base64
import binascii
import logging
import math
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

LOOK_TOOL = "mcp__host__look_at_made_file"
EXPORT_TOOLS = ("export_doc_to_pdf",)
CREATE_TOOLS = {"create_doc": "doc", "import_to_google_doc": "doc", "import_to_google_slides": "slides"}
EDIT_TOOLS = ("batch_update_doc", "modify_doc_text", "insert_doc_elements", "find_and_replace_doc",
              "update_paragraph_style", "create_table_with_data", "insert_doc_image", "update_doc_headers_footers")
MAKING_TOOLS = EXPORT_TOOLS + tuple(CREATE_TOOLS)
DOWNLOAD_TOOL = "get_drive_file_download_url"

SPARSE_WORDS = 40          # a page of prose holds 300 to 600 words; one line holds about 12
MAX_IMAGES = 4
MAX_BYTES = 40 * 1024 * 1024
_RUNS: Dict[int, Dict[str, Any]] = {}

RULE = (
    "CHECK WHAT YOU MADE BEFORE YOU DESCRIBE IT. When this task makes a document to hand over (a Google "
    "Doc, a deck, a PDF export), call look_at_made_file on it before you tell anyone about it, and describe "
    "it only from what that check showed: its real page count, what is on the pages. Never state a length, a "
    "format or that it meets a spec from what you meant to make. If the check shows a problem (blank pages, "
    "too many pages), fix it and check again, or say plainly what is wrong. A message about a document you "
    "have not looked at is sent back."
)

LOOK_DESCRIPTION = (
    "LOOK AT A DOCUMENT THIS TASK MADE, before you describe it to anyone: a PDF exported from a Google Doc, a "
    "Google Doc or deck this task created. Give the Drive file id the making tool returned. Returns the number "
    "of pages, the words on each page, which pages are blank or nearly blank, and pictures of the first pages "
    "(and the first blank one) so you can see them. page_limit: the most pages the request or the assignment's "
    "directions allow, when they state one. Read-only; it reads only files this task made."
)
LOOK_SCHEMA = {"type": "object", "required": ["file_id"], "properties": {
    "file_id": {"type": "string", "description": "the Drive file id the making tool returned (the PDF's id for an export)"},
    "page_limit": {"type": "number", "description": "optional: the most pages the request or the directions allow"},
    "pages": {"type": "array", "items": {"type": "integer"},
              "description": "optional: page numbers to see as pictures (up to 4) instead of the default ones"}}}


# -- what this request made -----------------------------------------------------------------------

def _run(request_id: Any) -> Dict[str, Any]:
    rid = int(request_id)
    if rid not in _RUNS and len(_RUNS) > 300:
        for old in sorted(_RUNS, key=lambda k: _RUNS[k].get("at", 0))[:100]:
            _RUNS.pop(old, None)
    return _RUNS.setdefault(rid, {"made": [], "sent_back": set(), "at": time.time()})


def made(request_id: Any) -> List[Dict[str, Any]]:
    if request_id is None:
        return []
    try:
        return list(_RUNS.get(int(request_id), {}).get("made") or [])
    except (TypeError, ValueError):
        return []


def forget(request_id: Any) -> None:
    try:
        _RUNS.pop(int(request_id), None)
    except (TypeError, ValueError):
        pass


def makes_documents(tools: Any) -> bool:
    """Whether a run holding these tools can make a document to hand over."""
    return any(str(t).split("__")[-1] in MAKING_TOOLS for t in (tools or []) if str(t).startswith("mcp__"))


def _text_of(response: Any) -> str:
    if response is None:
        return ""
    if isinstance(response, str):
        return response
    if isinstance(response, dict):
        if "content" in response:
            return _text_of(response["content"])
        if "text" in response:
            return str(response.get("text") or "")
        if "result" in response:
            return _text_of(response["result"])
        return " ".join(_text_of(v) for v in response.values() if isinstance(v, (str, list, dict)))
    if isinstance(response, list):
        return "\n".join(_text_of(v) for v in response)
    return str(response)


_EXPORT_ID = re.compile(r"\(ID:\s*([A-Za-z0-9_-]{10,})")
_DRIVE_LINK = re.compile(r"/(?:document|presentation|file|spreadsheets)/d/([A-Za-z0-9_-]{10,})")
_LABELED_ID = re.compile(r"\b(?:ID|Id|id|document_id|documentId|presentation_id|presentationId|file_id|fileId)\b[\"']?\s*[:=]\s*[\"']?([A-Za-z0-9_-]{20,})")
_SAVED_AS = re.compile(r"saved to Drive as '([^']{1,200})'")
_ERROR = re.compile(r"^\s*(?:error\b|failed\b|exception\b)", re.I)


def _made_id(short: str, text: str) -> str:
    for rx in ((_EXPORT_ID, _DRIVE_LINK, _LABELED_ID) if short in EXPORT_TOOLS else (_DRIVE_LINK, _LABELED_ID, _EXPORT_ID)):
        m = rx.search(text)
        if m:
            return m.group(1)
    return ""


def note_result(request_id: Any, tool: str, args: Optional[Dict[str, Any]], response: Any) -> Optional[Dict[str, Any]]:
    """Record a document this request made, from a call that ran (PostToolUse). Returns the record."""
    if request_id is None or not str(tool or "").startswith("mcp__"):
        return None
    parts = str(tool).split("__")
    if len(parts) < 3:
        return None
    server, short = parts[1], parts[-1]
    if short not in MAKING_TOOLS and short not in EDIT_TOOLS:
        return None
    args = dict(args or {})
    text = _text_of(response)
    if isinstance(response, dict) and response.get("is_error") or _ERROR.match(text or ""):
        return None
    state = _run(request_id)
    if short in EDIT_TOOLS:
        doc = str(args.get("document_id") or args.get("documentId") or "")
        for rec in state["made"]:
            if doc and rec["file_id"] == doc and rec.get("look"):
                # Changed after it was looked at: what the look showed is no longer what it is.
                rec["look"] = None
                rec["looked"] = None
        return None
    file_id = _made_id(short, text)
    if not file_id:
        logger.info("[madedocs] #%s %s made a document but its id is not in the reply", request_id, short)
        file_id = f"unknown-{len(state['made']) + 1}"
    name = ""
    m = _SAVED_AS.search(text)
    if m:
        name = m.group(1)
    rec = {"file_id": file_id, "server": server, "tool": short, "kind": "pdf" if short in EXPORT_TOOLS
           else CREATE_TOOLS[short], "name": name or str(args.get("title") or args.get("pdf_filename") or ""),
           "email": str(args.get("user_google_email") or ""), "source": str(args.get("document_id") or ""),
           "looked": None, "look": None, "page_limit": None, "at": time.time()}
    state["made"] = [r for r in state["made"] if r["file_id"] != file_id] + [rec]
    state["at"] = time.time()
    logger.info("[madedocs] #%s made a %s on %s (%s)", request_id, rec["kind"], server, short)
    return rec


# -- looking at it --------------------------------------------------------------------------------

def _reader() -> Any:
    from .. import chatfiles
    return chatfiles._file_reader()


async def _call_connection(tool: str, args: Dict[str, Any]) -> str:
    """One call to a connection the bot holds, through the gateway's own pool (the run's server config)."""
    from . import jevagent
    from .executor import _USER_MCP_SERVERS
    async with jevagent.ToolBox(None, _USER_MCP_SERVERS) as box:
        return _text_of(await box.call(tool, args))


_B64_RUN = re.compile(r"[A-Za-z0-9+/=\s]{400,}")
_SAVED_TO = re.compile(r"Saved to:\s*(/[^\n]+?)\s*$", re.M)


def _pdf_from_reply(text: str) -> bytes:
    for block in _B64_RUN.findall(text or ""):
        raw = "".join(block.split())
        try:
            data = base64.b64decode(raw + "=" * (-len(raw) % 4), validate=False)
        except (binascii.Error, ValueError):
            continue
        if data.startswith(b"%PDF"):
            return data
    m = _SAVED_TO.search(text or "")
    if m:
        path = os.path.realpath(m.group(1))
        home = os.path.realpath(os.path.expanduser("~"))
        if path.startswith(home + os.sep) and os.path.isfile(path) and os.path.getsize(path) <= MAX_BYTES:
            with open(path, "rb") as fh:
                data = fh.read()
            if data.startswith(b"%PDF"):
                return data
    return b""


async def fetch(rec: Dict[str, Any]) -> bytes:
    """The PDF of a made document, read through the connection that made it."""
    args: Dict[str, Any] = {"file_id": rec["file_id"], "return_base64": True}
    if rec.get("email"):
        args["user_google_email"] = rec["email"]
    if rec.get("kind") in ("doc", "slides"):
        args["export_format"] = "pdf"
    tool = f"mcp__{rec['server']}__{DOWNLOAD_TOOL}"
    text = await _call_connection(tool, args)
    data = _pdf_from_reply(text)
    if not data and re.search(r"return_base64", text or "", re.I):
        # An older server version without return_base64: it still saves the file and says where.
        args.pop("return_base64", None)
        data = _pdf_from_reply(await _call_connection(tool, args))
    return data


def _ink(jpeg: bytes) -> float:
    """Share of a page picture that is not paper (0.0 for an empty page)."""
    import io
    from PIL import Image
    with Image.open(io.BytesIO(jpeg)) as im:
        g = im.convert("L")
        hist = g.histogram()
    total = sum(hist) or 1
    return sum(hist[:200]) / total


def measure(data: bytes, kind: str = "pdf") -> Dict[str, Any]:
    """Pages, words on each, blank and nearly blank pages, from the bot's own PDF reader."""
    reader = _reader()
    texts = reader.pdf_page_texts(data)
    words = [len(t.split()) for t in texts]
    n = len(words)
    empty = [i + 1 for i, w in enumerate(words) if w == 0]
    blank: List[int] = []
    if empty:
        for page, jpeg in zip(empty, reader.pdf_page_images(data, pages=empty[:60], scale=0.25)):
            if _ink(jpeg) < 0.002:
                blank.append(page)
    sparse = [i + 1 for i, w in enumerate(words) if 0 < w < SPARSE_WORDS and 0 < i < n - 1]
    if kind == "slides":
        sparse = []      # a slide holds few words by design
    sparse_flag = len(sparse) >= 2 and len(sparse) * 4 >= n
    return {"pages": n, "words": words, "blank": blank, "sparse": sparse, "sparse_flag": sparse_flag,
            "total_words": sum(words)}


def _runs(pages: List[int]) -> str:
    """[2,3,4,9] -> "2 to 4, 9"."""
    out: List[str] = []
    start = prev = None
    for p in pages:
        if start is None:
            start = prev = p
        elif p == prev + 1:
            prev = p
        else:
            out.append(f"{start}" if start == prev else f"{start} to {prev}")
            start = prev = p
    if start is not None:
        out.append(f"{start}" if start == prev else f"{start} to {prev}")
    return ", ".join(out)


def facts(rec: Dict[str, Any]) -> str:
    m = rec.get("look") or {}
    n = m.get("pages", 0)
    what = f"\"{rec['name']}\"" if rec.get("name") else "the document"
    out = [f"{what} has {n} page{'s' if n != 1 else ''} and {m.get('total_words', 0)} words."]
    if m.get("blank"):
        out.append(f"Page{'s' if len(m['blank']) > 1 else ''} {_runs(m['blank'])} {'are' if len(m['blank']) > 1 else 'is'} blank.")
    if m.get("sparse_flag"):
        out.append(f"Pages {_runs(m['sparse'])} hold fewer than {SPARSE_WORDS} words each: nearly blank, "
                   "a line or two on a page.")
    lim = rec.get("page_limit")
    if lim and n > math.ceil(lim):
        out.append(f"That is over the {lim:g}-page limit.")
    return " ".join(out)


def _show_pages(m: Dict[str, Any], asked: Any) -> List[int]:
    n = m["pages"]
    if isinstance(asked, list) and asked:
        pages = [int(p) for p in asked if str(p).lstrip("-").isdigit() and 0 < int(p) <= n]
    else:
        pages = [1, 2, n] + (m["blank"][:1] or m["sparse"][:1])
    return list(dict.fromkeys(p for p in pages if 0 < p <= n))[:MAX_IMAGES]


async def look(args: Dict[str, Any], request: Any) -> Tuple[str, List[bytes]]:
    """look_at_made_file: (what was measured, page pictures)."""
    rid = getattr(request, "id", None)
    fid = str((args or {}).get("file_id") or "").strip()
    recs = made(rid)
    rec = next((r for r in recs if r["file_id"] == fid), None)
    if rec is None:
        if not recs:
            return ("This task has not made a document to look at. look_at_made_file reads only a file this task "
                    "made (an export to PDF, a Doc or deck it created). Read anything else with the connection's "
                    "own read tools."), []
        ids = ", ".join(f"{r['file_id']} ({r['kind']})" for r in recs)
        return f"No document this task made has that id. Made in this task: {ids}.", []
    try:
        data = await fetch(rec)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[madedocs] #%s could not fetch %s: %s", rid, rec["file_id"], type(exc).__name__)
        return (f"Could not read the file through {rec['server']} just now ({type(exc).__name__}). Try once more; "
                "if it still fails, say plainly that the document was not checked."), []
    if not data:
        return (f"{rec['server']} did not hand back the file as a PDF. Try once more; if it still fails, say plainly "
                "that the document was not checked."), []
    import asyncio
    m = await asyncio.to_thread(measure, data, rec.get("kind") or "pdf")
    try:
        lim = float(args.get("page_limit")) if args.get("page_limit") not in (None, "") else None
    except (TypeError, ValueError):
        lim = None
    if lim and lim > 0:
        rec["page_limit"] = lim
    rec["look"] = m
    rec["looked"] = time.time()
    shown = _show_pages(m, (args or {}).get("pages"))
    images = await asyncio.to_thread(_reader().pdf_page_images, data, shown, 1.0) if shown else []
    words = m["words"]
    listing = ", ".join(f"p{i + 1}: {w}" for i, w in enumerate(words[:40])) + (" ..." if len(words) > 40 else "")
    text = (facts(rec) + f"\nWords on each page: {listing}.\n"
            + (f"Pictures of page{'s' if len(shown) > 1 else ''} {_runs(sorted(shown))} follow.\n" if images else "")
            + "Describe this document only from what is measured here and what the pictures show.")
    logger.info("[madedocs] #%s looked at %s: %d pages, %d blank, %d sparse", rid, rec["file_id"], m["pages"],
                len(m["blank"]), len(m["sparse"]))
    return text, images


# -- what a message may say about it ------------------------------------------------------------

_NUM_WORDS = {"one": 1, "single": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
              "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20}
_NUM = r"(\d+(?:\.\d+)?|" + "|".join(_NUM_WORDS) + r")"
_CLAIM = re.compile(r"(?<![\w.])" + _NUM + r"(?:\s*(?:to|-|–|or|and)\s*" + _NUM + r")?(?:\s*|-)pages?\b", re.I)
_ABOUT_DOC = re.compile(r"\b(pdf|docs?|document|file|attach\w*|pages?|link|draft|deck|slides?|essay|paper|memo|"
                        r"report|deliverable|ready|done|finished|here it is|here's)\b|docs\.google\.com|"
                        r"drive\.google\.com", re.I)
_BLANK_WORDS = re.compile(r"\b(blank|empty|one line (?:on|per) (?:each |a )?page)\b", re.I)


def _n(word: str) -> float:
    w = word.lower()
    return float(_NUM_WORDS[w]) if w in _NUM_WORDS else float(w)


def page_claims(text: str) -> List[Tuple[float, float]]:
    """The page counts or ranges a text gives ("just under two pages" -> (2, 2), "1.5 to 2 page" -> (1.5, 2))."""
    out: List[Tuple[float, float]] = []
    for m in _CLAIM.finditer(text or ""):
        a = _n(m.group(1))
        b = _n(m.group(2)) if m.group(2) else a
        out.append((min(a, b), max(a, b)))
    return out


def _consistent(n: int, lo: float, hi: float) -> bool:
    return math.floor(lo) - 1 <= n <= math.ceil(hi)


def _says_count(text: str, n: int) -> bool:
    return any(lo <= n <= hi and lo == hi for lo, hi in page_claims(text)) or bool(
        re.search(rf"\b{n}\s*(?:-|\s)?pages?\b", text or "", re.I))


def problems(rec: Dict[str, Any], text: str, request_text: str = "") -> str:
    """What the message gets wrong about one looked-at document, from the measurement ("" when nothing)."""
    m = rec.get("look") or {}
    n = int(m.get("pages") or 0)
    if not n:
        return ""
    claims = page_claims(text)
    says_count = _says_count(text, n)
    limit = rec.get("page_limit")
    if not limit:
        asked = page_claims(request_text)
        limit = max((hi for _, hi in asked), default=None)
    issues: List[str] = []
    if claims and not says_count and not any(_consistent(n, lo, hi) for lo, hi in claims):
        said = ", ".join(f"{lo:g}" if lo == hi else f"{lo:g} to {hi:g}" for lo, hi in claims)
        issues.append(f"The message gives the length as {said} page{'s' if claims[-1][1] != 1 else ''}, but it "
                      f"measures {n} pages.")
    broken = bool(m.get("blank")) or bool(m.get("sparse_flag"))
    if broken and not (says_count or _BLANK_WORDS.search(text or "")):
        issues.append("The message does not say that pages are blank or nearly blank.")
    if limit and n > math.ceil(limit) and not says_count:
        issues.append(f"It is {n} pages, over the {limit:g}-page limit, and the message does not say so.")
    if not issues:
        return ""
    return facts(rec) + " " + " ".join(issues)


def check_message(request_id: Any, text: str, request_text: str = "") -> str:
    """Why this message about a made document may not go out yet, or "" when it may."""
    recs = made(request_id)
    if not recs or not _ABOUT_DOC.search(text or ""):
        return ""
    state = _run(request_id)
    for rec in recs:
        if rec.get("look") is None and rec["file_id"] not in state["sent_back"]:
            state["sent_back"].add(rec["file_id"])
            what = f"\"{rec['name']}\"" if rec.get("name") else f"the {('PDF' if rec['kind'] == 'pdf' else rec['kind'])}"
            return (f"Not sent. This task made {what} (file id {rec['file_id']}) and has not looked at it. Call "
                    f"look_at_made_file with file_id \"{rec['file_id']}\" (and page_limit when the request or the "
                    "directions give one), then describe it only from what the check shows: its real page count "
                    "and what is on the pages. If this message is not about that document, send it again unchanged.")
    found = [p for p in (problems(r, text, request_text) for r in recs if r.get("look")) if p]
    if not found:
        return ""
    return ("Not sent. Measured: " + " ".join(found) + " Fix the document and look at it again before you hand it "
            "over, or say plainly what is wrong with it, giving the measured page count.")


def last_assistant_text(transcript_path: str) -> str:
    """The text of the run's last assistant turn, read from Claude Code's own transcript (the Stop hook's
    transcript_path), so the end check never depends on how far the message stream has been read."""
    if not transcript_path or not os.path.isfile(transcript_path):
        return ""
    import json
    try:
        with open(transcript_path, "rb") as fh:
            fh.seek(max(0, os.path.getsize(transcript_path) - 400_000))
            lines = fh.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    found: List[str] = []
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        kind = row.get("type")
        if kind not in ("assistant", "user"):
            continue
        if kind == "user":
            break       # the turn before the last tool result or prompt: the closing turn is what came after
        content = (row.get("message") or {}).get("content") or []
        if any(isinstance(b, dict) and b.get("type") == "tool_use" for b in content):
            break
        texts = [str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        found = texts + found
    return "\n".join(t for t in found if t).strip()

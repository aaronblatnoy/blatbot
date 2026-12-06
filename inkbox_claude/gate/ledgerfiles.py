"""Stored group files as host tools (Gondroid, LEDGER_FILES=1).

The ledger (inkbox_claude/teamledger.py, deploy/gondroid/gondroid.py) keeps every file posted in a
trusted Telegram chat: the original bytes under <ledger>/files/, an entry in files/index.json
(original name, sender, chat, date) and the text read from it in files/text/<stored>.txt. These
tools let a run find, read and post those files:

  search_stored_files  words matched against the original name, sender, chat, date and the file's
                       text, optional sender and date filters; best match first, newest first among
                       equals; an empty query lists the newest files.
  read_stored_file     the text of one stored file, in pages.
  post_stored_file     posts the original file into the chat the request came from, and only there,
                       through the ledger's guarded send_document.

Registered only when TELEGRAM_LEDGER and LEDGER_FILES are on, so Blatbot never sees them.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SEARCH_TOOL = "mcp__host__search_stored_files"
READ_TOOL = "mcp__host__read_stored_file"
POST_TOOL = "mcp__host__post_stored_file"
TOOLS = (SEARCH_TOOL, READ_TOOL, POST_TOOL)
SCOPE = "stored_files"

PAGE_CHARS = 8000
SNIPPET = 240


def _flag(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def registered() -> bool:
    """Whether the tools exist in this instance at all (Gondroid's profile turns both on)."""
    return _flag("TELEGRAM_LEDGER") and _flag("LEDGER_FILES")


SEARCH_DESCRIPTION = (
    "SEARCH THE FILES POSTED IN THE TEAM'S TELEGRAM CHATS (documents, PDFs, decks, writeups, debriefs, "
    "transcripts, sheets, photos, voice notes), by people and by other bots. Every file posted in a trusted "
    "chat is kept. Words are matched against the file name, who sent it, the chat, the date and the text "
    "inside the file. Optional sender and date filters. Returns each match's stored_name (for "
    "read_stored_file and post_stored_file), original name, sender, chat, date and a matching snippet. "
    "An empty query lists the newest files.")
SEARCH_SCHEMA = {"type": "object", "properties": {
    "query": {"type": "string", "description": "words to look for: a topic, a person named in it, part of the "
                                               "file name, a kind of file (writeup, deck, transcript). Empty lists the newest."},
    "sender": {"type": "string", "description": "only files sent by someone whose name contains this; omit for anyone"},
    "since": {"type": "string", "description": "only files posted on or after this date, YYYY-MM-DD"},
    "until": {"type": "string", "description": "only files posted on or before this date, YYYY-MM-DD"},
    "limit": {"type": "integer", "description": "how many to return (default 8, at most 30)"},
}}

READ_DESCRIPTION = (
    "READ A STORED FILE from the team's chats: the text read out of it (a document's text, a photo's "
    "description and visible text). Give the stored_name search_stored_files printed. Long files come in "
    "pages; pass the offset it gives to continue.")
READ_SCHEMA = {"type": "object", "required": ["stored_name"], "properties": {
    "stored_name": {"type": "string", "description": "the stored_name from search_stored_files"},
    "offset": {"type": "integer", "description": "character to start from (default 0)"},
}}

POST_DESCRIPTION = (
    "POST A STORED FILE (the original document, PDF, deck, photo) into this chat, the one the request came "
    "from. Use it when someone asks to send, share, circulate, forward, resend or post a file that was "
    "posted in the team's chats. Give the stored_name search_stored_files printed. It can post only here.")
POST_SCHEMA = {"type": "object", "required": ["stored_name"], "properties": {
    "stored_name": {"type": "string", "description": "the stored_name from search_stored_files"},
}}

PURPOSE = {
    SEARCH_TOOL: "FIND A FILE POSTED IN THE TEAM'S CHATS (a document, writeup, debrief, deck, PDF, transcript, "
                 "photo), by people or other bots: by its name, who sent it, when, or words inside it. Use it first "
                 "whenever someone asks for a document or anything that was posted.",
    READ_TOOL: "READ A STORED FILE'S TEXT by the stored_name search_stored_files printed. Read-only.",
    POST_TOOL: "POST A STORED FILE INTO THIS CHAT (send, share, circulate, forward the original file) by its "
               "stored_name. Only into the chat the request came from.",
}

GUIDANCE = (
    "STORED FILES: every file posted in the team's Telegram chats (documents, PDFs, decks, writeups, "
    "debriefs, transcripts, photos, by people and by other bots such as Samwise) is kept. Whenever someone "
    "asks for a document, a writeup, a deck, a file or anything that was posted, call search_stored_files "
    "first (with words from the ask: a person, a topic, a kind of file; a person's writeup may have been "
    "posted by their bot, so their name is matched in the file's text too). Read it with read_stored_file. "
    "When they ask to send, share, circulate, forward or post it, post the file itself with "
    "post_stored_file, then say in one line which file it was. Never say you cannot open or do not have a "
    "file before you have searched for it.")

# Words that name a kind of document: asking for one also matches the others.
_KIND = ["writeup", "write", "debrief", "memo", "summary", "notes", "note", "recap", "report", "doc", "document",
         "brief", "readout"]
SYNONYMS: Dict[str, List[str]] = {w: _KIND for w in _KIND}
SYNONYMS.update({
    "deck": ["deck", "slides", "pptx", "presentation"], "slides": ["deck", "slides", "pptx", "presentation"],
    "transcript": ["transcript"], "photo": ["photo", "image", "jpg", "png"], "picture": ["photo", "image", "jpg", "png"],
    "image": ["photo", "image", "jpg", "png"], "pdf": ["pdf"], "sheet": ["xlsx", "csv", "sheet", "spreadsheet"],
    "spreadsheet": ["xlsx", "csv", "sheet", "spreadsheet"], "script": ["script"], "prep": ["prep"],
    "voice": ["voice", "audio", "ogg"], "video": ["video", "mp4"],
})
STOP = set("""me the a an please file files copy of that this us to you can could would send give share forward resend
attach again back i my our it one for from and gondroid sent we want need get latest last newest most recent retrieve
fetch grab post drop pull up upload put find show where here chat groupchat group in into circulate everyone
team all with about on is was what which his her their its s up""".split())


def _lib() -> Any:
    from .. import teamledger
    return teamledger.lib()


def _tokens(q: str) -> List[str]:
    q = re.sub(r"['’]s\b", "", (q or "").lower())          # stanley's -> stanley
    q = q.replace("write-up", "writeup").replace("write up", "writeup")
    return [t for t in re.findall(r"[a-z0-9]+", q) if t not in STOP]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower())


def _transcript_texts(mod: Any) -> Dict[str, str]:
    """Original file name -> the text the ledger read from it, from the chat transcripts (photos mostly)."""
    out: Dict[str, str] = {}
    try:
        names = os.listdir(mod.TX_DIR)
    except OSError:
        return out
    for n in names:
        if not n.endswith(".jsonl"):
            continue
        try:
            with open(os.path.join(mod.TX_DIR, n), encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if r.get("file") and r.get("file_text"):
                        out[str(r["file"])] = str(r["file_text"])
        except OSError:
            continue
    return out


def text_for_search(mod: Any, stored: str, ent: Dict[str, Any], tx: Dict[str, str]) -> str:
    """A stored file's text without a vision call: the kept text, else what the transcript holds, else the
    text layer read locally now (and kept). Images and audio without kept text are matched by name only."""
    t = mod.cached_text(stored)
    if t is not None:
        return t
    name = ent.get("original_name") or stored
    if tx.get(name):
        return tx[name]
    low = name.lower()
    if low.endswith(mod.IMAGE_EXT) or mod.is_media(name):
        return ""
    none_mark = mod.text_path(stored)[:-len(".txt")] + ".none"
    if os.path.exists(none_mark):
        return ""     # no text layer: tried once; read_stored_file still tries the full read (scans by vision)
    try:
        with open(os.path.join(mod.FILES_DIR, stored), "rb") as f:
            data = f.read()
        text = (mod.file_text(name, data) or "").strip()
    except Exception as exc:  # noqa: BLE001
        logger.info("[ledgerfiles] no text layer in %s: %s", stored, type(exc).__name__)
        text = ""
    if text:
        mod.save_text(stored, text)
    else:
        try:
            os.makedirs(os.path.dirname(none_mark), exist_ok=True)
            open(none_mark, "w").close()
        except OSError:
            pass
    return text


def _date_ok(date: str, since: str, until: str) -> bool:
    d = (date or "")[:10]
    if since and d < since[:10]:
        return False
    if until and d > until[:10]:
        return False
    return True


def rank(idx: Dict[str, Dict[str, Any]], texts: Dict[str, str], query: str, sender: str = "",
         since: str = "", until: str = "") -> List[Tuple[int, str, str]]:
    """(score, stored, snippet) best first, newest first among equals. Each query word counts once, by
    the best place it was found: the file name 4, the sender 3, the date 2, the chat 1, the text 1 (plus 1
    more when it is in the text three or more times). A word's synonyms (writeup, debrief, memo...)
    count as the word. An empty query keeps every file (score 0)."""
    toks = _tokens(query)
    want_sender = (sender or "").strip().lower()
    out: List[Tuple[int, str, str]] = []
    for stored, ent in idx.items():
        if want_sender and want_sender not in str(ent.get("sender") or "").lower():
            continue
        if not _date_ok(str(ent.get("date") or ""), since, until):
            continue
        name = _norm(ent.get("original_name") or stored)
        who = _norm(ent.get("sender") or "")
        chat = _norm(ent.get("chat") or "")
        date = str(ent.get("date") or "")
        text = (texts.get(stored) or "")
        low = text.lower()
        score, first = 0, -1
        for t in toks:
            forms = SYNONYMS.get(t, [t])
            best = 0
            for w in forms:
                if w in name:
                    best = max(best, 4)
                if w in who:
                    best = max(best, 3)
                if w in date:
                    best = max(best, 2)
                if w in chat:
                    best = max(best, 1)
                pos = low.find(w) if len(w) > 2 else -1
                if pos >= 0:
                    hits = 2 if low.count(w) >= 3 else 1
                    best = max(best, hits)
                    if first < 0:
                        first = pos
            score += best
        if toks and score == 0:
            continue
        snippet = ""
        if first >= 0:
            a = max(0, first - SNIPPET // 3)
            snippet = " ".join(text[a:a + SNIPPET].split())
        elif text:
            snippet = " ".join(text[:SNIPPET].split())
        out.append((score, stored, snippet))
    out.sort(key=lambda x: (x[0], str(idx[x[1]].get("date") or ""), x[1]), reverse=True)
    return out


def search(args: Dict[str, Any]) -> str:
    mod = _lib()
    idx = mod.load_index()
    if not idx:
        return "No files are stored yet."
    try:
        limit = max(1, min(30, int(args.get("limit") or 8)))
    except (TypeError, ValueError):
        limit = 8
    tx = _transcript_texts(mod)
    texts = {k: text_for_search(mod, k, v, tx) for k, v in idx.items()}
    found = rank(idx, texts, str(args.get("query") or ""), str(args.get("sender") or ""),
                 str(args.get("since") or ""), str(args.get("until") or ""))
    if not found:
        return ("No stored file matches that. Try fewer or other words (a person, a topic, part of the file name), "
                "or an empty query for the newest files.")
    lines = [f"{len(found)} stored file(s) match; showing {min(limit, len(found))}, best match first:"]
    for score, stored, snip in found[:limit]:
        e = idx[stored]
        lines.append(f"- stored_name: {stored}\n  original name: {e.get('original_name')}\n  sent by: {e.get('sender')}"
                     f"\n  chat: {e.get('chat')}\n  date: {e.get('date')}" + (f"\n  snippet: {snip}" if snip else ""))
    return "\n".join(lines)


def _resolve(mod: Any, name: str) -> Optional[str]:
    idx = mod.load_index()
    name = os.path.basename((name or "").strip())
    if name in idx:
        return name
    same = sorted((k for k, v in idx.items() if (v.get("original_name") or "") == name), reverse=True)
    return same[0] if same else None


async def read(args: Dict[str, Any]) -> str:
    mod = _lib()
    stored = _resolve(mod, str(args.get("stored_name") or ""))
    if not stored:
        return "No stored file by that name. Use the stored_name search_stored_files printed."
    ent = mod.load_index()[stored]
    text = mod.cached_text(stored)
    if text is None:
        name = ent.get("original_name") or stored
        if mod.is_media(name):
            return (f"{name} is audio or video, sent by {ent.get('sender')} on {ent.get('date')}. It is kept but "
                    "not transcribed; post_stored_file can post it.")
        try:
            with open(os.path.join(mod.FILES_DIR, stored), "rb") as f:
                data = f.read()
            text = (await mod.extract(name, data)).strip()
        except Exception as exc:  # noqa: BLE001
            logger.info("[ledgerfiles] could not read %s: %s", stored, type(exc).__name__)
            text = ""
        if text:
            mod.save_text(stored, text)
    if not text:
        return (f"{ent.get('original_name')} (sent by {ent.get('sender')} on {ent.get('date')}) has no readable "
                "text. The original is kept; post_stored_file can post it.")
    try:
        offset = max(0, int(args.get("offset") or 0))
    except (TypeError, ValueError):
        offset = 0
    page = text[offset:offset + PAGE_CHARS]
    head = (f"{ent.get('original_name')}, sent by {ent.get('sender')} in {ent.get('chat')} on {ent.get('date')}. "
            f"Characters {offset} to {offset + len(page)} of {len(text)}.")
    tail = (f"\n(continues: call read_stored_file with offset {offset + len(page)})"
            if offset + len(page) < len(text) else "\n(end of file)")
    return head + "\n\n" + page + tail


def _request_chat(manager: Any, request: Any) -> Optional[str]:
    """The Telegram chat the request came from, or None."""
    if request is None or getattr(request, "schedule_id", None):
        return None
    from . import outcomes
    try:
        dest = outcomes._to_requester(manager, request, None)
    except Exception:  # noqa: BLE001
        dest = None
    if dest and dest.get("mode") == "telegram":
        tid = str((dest.get("meta") or {}).get("telegram_chat_id") or "")
        if tid:
            return tid
    chat = str(getattr(request, "chat_id", "") or "")
    if getattr(request, "mode", "") == "telegram" and chat.startswith("tg:"):
        return chat[3:]
    return None


async def post(args: Dict[str, Any], manager: Any, request: Any) -> str:
    from .. import teamledger
    if not teamledger.files_enabled():
        return "Posting stored files is off."
    mod = _lib()
    stored = _resolve(mod, str(args.get("stored_name") or ""))
    if not stored:
        return "No stored file by that name. Use the stored_name search_stored_files printed."
    chat = _request_chat(manager, request)
    if not chat:
        return "This request did not come from a Telegram chat, so there is nowhere to post the file."
    if not teamledger.may_send_to(chat):
        return "This chat is not one the file can be posted in."
    name = mod.load_index()[stored].get("original_name") or stored
    try:
        await mod.send_document(chat, stored, None)
    except Exception as exc:  # noqa: BLE001
        logger.error("[ledgerfiles] post of %s failed: %s", stored, type(exc).__name__)
        return f"Could not post {name} just now ({type(exc).__name__})."
    logger.info("[ledgerfiles] #%s posted stored file %s", getattr(request, "id", "?"), stored)
    return f"Posted {name} in this chat. Do not post it again; say in one line which file it was."

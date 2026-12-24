"""Stored group files as host tools (the team instance, LEDGER_FILES=1).

The ledger (inkbox_claude/teamledger.py and the team instance's deploy script) keeps every file posted in a
trusted Telegram chat: the original bytes under <ledger>/files/, an entry in files/index.json
(original name, sender, chat, date) and the text read from it in files/text/<stored>.txt. These
tools let a run find, read and post those files:

  search_stored_files  words matched against the original name, sender, chat, date and the file's
                       text, optional sender and date filters; best match first, newest first among
                       equals; an empty query lists the newest files.
  read_stored_file     the text of one stored file, in pages.
  post_stored_file     posts the original file into the chat the request came from, and only there,
                       through the ledger's guarded send_document.

The same three tools, same names and behaviour, work on either store:

  Team     (TELEGRAM_LEDGER and LEDGER_FILES on): the ledger's files, seen by every run (the team's
           chats are shared), posted through the ledger's guarded send_document.
  Blatbot  (any other instance, FILE_STORE on by default): the channel file store
           (inkbox_claude/filestore.py), every file received on iMessage, SMS, email, WhatsApp and
           Telegram. The owner's own requests (the verified sender, as access asks judge it) see every
           file; anyone else's request sees only the files sent in the chat it was asked in. A file
           is posted back only into that same chat, through the gateway's normal send.
"""

from __future__ import annotations
from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, private as _private  # noqa: F401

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


def ledger_mode() -> bool:
    """The team instance: the tools read the ledger's files."""
    return _flag("TELEGRAM_LEDGER") and _flag("LEDGER_FILES")


def registered() -> bool:
    """Whether the tools exist in this instance at all: the ledger's files (the team instance) or the
    channel file store (Blatbot, unless FILE_STORE=0)."""
    if ledger_mode():
        return True
    from .. import filestore
    return filestore.enabled()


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
    "chat": {"type": "string", "description": "only files sent in a chat whose name contains this (a person's name, a group's title); omit for any"},
    "episode": {"type": "string", "description": "only the files that came with this memory episode (the id memory_episodes printed)"},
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
POST_SCHEMA = {"type": "object", "properties": {
    "stored_name": {"type": "string", "description": "the stored_name from search_stored_files"},
    "path": {"type": "string", "description": "a file held in this run's working area"},
    "caption": {"type": "string", "description": "caption to send with the file"},
}, "oneOf": [{"required": ["stored_name"]}, {"required": ["path"]}], "additionalProperties": False}


PURPOSE = {
    SEARCH_TOOL: "FIND A FILE POSTED IN THE TEAM'S CHATS (a document, writeup, debrief, deck, PDF, transcript, "
                 "photo), by people or other bots: by its name, who sent it, when, or words inside it. Use it first "
                 "whenever someone asks for a document or anything that was posted.",
    READ_TOOL: "READ A STORED FILE'S TEXT by the stored_name search_stored_files printed. Read-only.",
    POST_TOOL: "POST A STORED FILE INTO THIS CHAT (send, share, circulate, forward the original file) by its "
               "stored_name. Only into the chat the request came from.",
}

# The team's other bots, named as examples in the guidance (private, per instance), e.g. " such as Sam's bot".
_OTHER_BOTS = _private("ledgerfiles", "other_bots", "")
GUIDANCE = (
    "STORED FILES: every file posted in the team's Telegram chats (documents, PDFs, decks, writeups, "
    f"debriefs, transcripts, photos, by people and by other bots{_OTHER_BOTS}) is kept. Whenever someone "
    "asks for a document, a writeup, a deck, a file or anything that was posted, call search_stored_files "
    "first (with words from the ask: a person, a topic, a kind of file; a person's writeup may have been "
    "posted by their bot, so their name is matched in the file's text too). Read it with read_stored_file. "
    "When they ask to send, share, circulate, forward or post it, post the file itself with "
    "post_stored_file, then say in one line which file it was. Never say you cannot open or do not have a "
    "file before you have searched for it.")

# Blatbot's wording: the same tools over every file it received, on every channel.
STORE_SEARCH_DESCRIPTION = (
    "SEARCH THE FILES PEOPLE SENT BLATBOT (photos, screenshots, PDFs, documents, decks, sheets, voice notes) on "
    "iMessage, SMS, email, WhatsApp and Telegram. Every file received is kept. Words are matched against the file "
    "name, who sent it, the chat, the date and the text inside the file. Optional sender and date filters. Returns "
    "each match's stored_name (for read_stored_file and post_stored_file), original name, sender, chat, date and a "
    "matching snippet. An empty query lists the newest files. Optional chat filter, or episode (the files that came "
    f"with one memory episode). {_OWNER_FIRST}'s own requests see every file; anyone else sees only the files sent in the chat "
    "they asked in.")
STORE_READ_DESCRIPTION = (
    "READ A STORED FILE someone sent: the text read out of it (a document's text, a photo's description and "
    "visible text). Give the stored_name search_stored_files printed. Long files come in pages; pass the offset it "
    "gives to continue.")
STORE_POST_DESCRIPTION = (
    "POST A STORED FILE (the original photo, PDF, document) into this chat, the one the request came from. Use it "
    "when someone asks to send, share, forward or resend a file that was sent before. Give the stored_name "
    "search_stored_files printed. It can post only here.")
STORE_PURPOSE = {
    SEARCH_TOOL: "FIND A FILE SOMEONE SENT (a photo, screenshot, PDF, document, deck, voice note) on any channel: by "
                 "its name, who sent it, when, or words inside it. Use it first whenever someone asks for a file or "
                 "anything that was sent.",
    READ_TOOL: "READ A STORED FILE'S TEXT by the stored_name search_stored_files printed. Read-only.",
    POST_TOOL: "POST A STORED FILE INTO THIS CHAT (send, share, forward the original file) by its stored_name. Only "
               "into the chat the request came from.",
}
STORE_GUIDANCE = (
    "STORED FILES: every file people sent (photos, screenshots, PDFs, documents, decks, voice notes, on iMessage, "
    "SMS, email, WhatsApp and Telegram) is kept. Whenever someone asks for a file, a document, a photo or anything "
    "that was sent, call search_stored_files first (with words from the ask: a person, a topic, a kind of file). "
    "Read it with read_stored_file. When they ask to send, share or forward it, post the file itself with "
    "post_stored_file, then say in one line which file it was. Never say you cannot open or do not have a file "
    "before you have searched for it.")


def guidance() -> str:
    from .artifactguard import RULE
    return (GUIDANCE if ledger_mode() else STORE_GUIDANCE) + "\n" + RULE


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
attach again back i my our it one for from and sent we want need get latest last newest most recent retrieve
fetch grab post drop pull up upload put find show where here chat groupchat group in into circulate everyone
team all with about on is was what which his her their its s up""".split())
# The instances' own names are never a search word either (private, per instance).
STOP |= {str(w).lower() for w in (_private("ledgerfiles", "stop_words", []) or [])}


def _lib() -> Any:
    """The store the tools read: the ledger (as configured by teamledger) or the
    channel file store. Both have the same index, text cache and readers."""
    if ledger_mode():
        from .. import teamledger
        return teamledger.lib()
    from .. import filestore
    return filestore


def _path(mod: Any, stored: str, ent: Dict[str, Any]) -> str:
    return str(ent.get("path") or os.path.join(mod.FILES_DIR, stored))


def _visible(manager: Any, request: Any) -> Optional[Any]:
    """None when the request may see every stored file, else a test an index entry must pass.
    The ledger's files are the team's, seen by every run. In the channel store, the owner's own
    request sees everything; anyone else's only what was sent in the chat it was asked in."""
    if ledger_mode():
        return None
    if request is not None and manager is not None:
        for fn in ("_asked_by_owner", "_is_owner_request"):
            check = getattr(manager, fn, None)
            try:
                if callable(check) and check(request):
                    return None
            except Exception:  # noqa: BLE001
                pass
    chat = str(getattr(request, "chat_id", "") or "")
    return lambda ent: bool(chat) and str(ent.get("chat_id") or "") == chat


def _index(mod: Any, manager: Any = None, request: Any = None) -> Dict[str, Any]:
    idx = mod.load_index()
    ok = _visible(manager, request)
    return idx if ok is None else {k: v for k, v in idx.items() if ok(v)}


def _tokens(q: str) -> List[str]:
    q = re.sub(r"['’]s\b", "", (q or "").lower())          # sam's -> sam
    q = q.replace("write-up", "writeup").replace("write up", "writeup")
    return [t for t in re.findall(r"[a-z0-9]+", q) if t not in STOP]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower())


def _transcript_texts(mod: Any) -> Dict[str, str]:
    """Original file name -> the text the ledger read from it, from the chat transcripts (photos mostly)."""
    out: Dict[str, str] = {}
    try:
        names = os.listdir(getattr(mod, "TX_DIR", "") or "")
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
        with open(_path(mod, stored, ent), "rb") as f:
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


def search(args: Dict[str, Any], manager: Any = None, request: Any = None) -> str:
    mod = _lib()
    idx = _index(mod, manager, request)
    if not idx:
        return "No files are stored yet." if ledger_mode() or not mod.load_index() else \
            "No files were sent in this chat."
    try:
        limit = max(1, min(30, int(args.get("limit") or 8)))
    except (TypeError, ValueError):
        limit = 8
    if not ledger_mode():
        idx = _narrow(idx, manager, str(args.get("chat") or ""), str(args.get("episode") or ""))
        if not idx:
            return "No stored file matches that chat or episode."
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
        lines.append(f"- stored_name: {stored}\n  original name: {e.get('original_name')}\n  sent by: {e.get('sender') or 'unknown'}"
                     f"\n  chat: {e.get('chat') or 'unknown'}\n  date: {e.get('date')}" + (f"\n  snippet: {snip}" if snip else ""))
    return "\n".join(lines)


def _narrow(idx: Dict[str, Any], manager: Any, chat: str, episode: str) -> Dict[str, Any]:
    """The channel store's files narrowed to one chat (words of its name) or to one memory episode's
    files (gate/episodes.py). Only ever narrows what the request may already see."""
    chat, episode = chat.strip().lower(), episode.strip()
    if not chat and not episode:
        return idx
    store = getattr(manager, "store", None)
    if episode:
        from . import episodes
        ep = episodes.get(store, episode) if store is not None else None
        keep = {f["stored_name"] for f in episodes.files_of(ep, idx)} if ep else set()
        idx = {k: v for k, v in idx.items() if k in keep}
    if chat:
        label = None
        if store is not None:
            from . import episodes
            names = episodes.Names(store)
            label = names.label
        idx = {k: v for k, v in idx.items()
               if chat in (str(v.get("chat") or "") + " " + (label(str(v.get("chat_id") or "")) if label else "")).lower()}
    return idx


def _resolve(mod: Any, name: str, manager: Any = None, request: Any = None) -> Optional[str]:
    idx = _index(mod, manager, request)
    name = os.path.basename((name or "").strip())
    if name in idx:
        return name
    same = sorted((k for k, v in idx.items() if (v.get("original_name") or "") == name), reverse=True)
    return same[0] if same else None


async def read(args: Dict[str, Any], manager: Any = None, request: Any = None) -> str:
    mod = _lib()
    stored = _resolve(mod, str(args.get("stored_name") or ""), manager, request)
    if not stored:
        return "No stored file by that name. Use the stored_name search_stored_files printed."
    ent = mod.load_index()[stored]
    text = mod.cached_text(stored)
    if text is None:
        name = ent.get("original_name") or stored
        if mod.is_media(name):
            return (f"{name} is audio or video, sent by {ent.get('sender') or 'unknown'} on {ent.get('date')}. It is kept but "
                    "not transcribed; post_stored_file can post it.")
        try:
            with open(_path(mod, stored, ent), "rb") as f:
                data = f.read()
            text = (await mod.extract(name, data)).strip()
        except Exception as exc:  # noqa: BLE001
            logger.info("[ledgerfiles] could not read %s: %s", stored, type(exc).__name__)
            text = ""
        if text:
            mod.save_text(stored, text)
    if not text:
        return (f"{ent.get('original_name')} (sent by {ent.get('sender') or 'unknown'} on {ent.get('date')}) has no readable "
                "text. The original is kept; post_stored_file can post it.")
    try:
        offset = max(0, int(args.get("offset") or 0))
    except (TypeError, ValueError):
        offset = 0
    page = text[offset:offset + PAGE_CHARS]
    head = (f"{ent.get('original_name')}, sent by {ent.get('sender') or 'unknown'} in {ent.get('chat') or 'an unknown chat'} on {ent.get('date')}. "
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
    if args.get("path") or not ledger_mode():
        return await _post_from_store(args, manager, request)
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


async def _post_from_store(args: Dict[str, Any], manager: Any, request: Any) -> str:
    """Blatbot: the stored original, sent into the chat the request came from (the requester's own
    destination, as a reply), on whatever channel that chat is on. Under its original name, so the
    media directory's file names never go out."""
    import shutil
    from .. import filestore
    if not filestore.enabled() and not ledger_mode():
        return "Posting stored files is off."
    if manager is None or request is None or getattr(request, "schedule_id", None):
        return "This request did not come from a chat, so there is nowhere to post the file."
    from . import artifactguard, destination, outcomes, replyfiles
    if args.get("path") and args.get("stored_name"):
        return "Give path or stored_name, not both."
    try:
        dest = outcomes._to_requester(manager, request, None)
    except Exception:  # noqa: BLE001
        dest = None
    if not dest or not dest.get("requester"):
        return "This request did not come from a chat, so there is nowhere to post the file."
    if args.get("path"):
        if not artifactguard.owner(request, manager):
            return "Local file posting is only available for the owner's own request."
        src = artifactguard.own_path(request, str(args["path"]))
        if not src:
            return "That path is outside this run's working area and recorded output files."
        name = os.path.basename(src)
        stored = None
    else:
        mod = _lib()
        stored = _resolve(mod, str(args.get("stored_name") or ""), manager, request)
        if not stored:
            return "No stored file by that name. Use the stored_name search_stored_files printed."
        ent = mod.load_index()[stored]
        name = ent.get("original_name") or stored
        src = _path(mod, stored, ent)
    if not os.path.isfile(src):
        return f"The original of {name} is no longer on disk or is not a regular file."
    caption = str(args.get("caption") or name)
    reason = artifactguard.refusal(request, manager, POST_TOOL, {"path": src, "caption": caption})
    if reason:
        return reason
    kind = replyfiles.kind_of_path(name)
    # Telegram's playable-video endpoint accepts MP4; other video containers go as documents.
    if dest["mode"] == "telegram" and kind == "clip" and not name.lower().endswith(".mp4"):
        kind = "file"
    if dest["mode"] == "telegram" and kind == "photo" and not name.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
        kind = "file"
    limits = {"telegram": 10 if kind == "photo" else 50, "email": 20, "imessage": 100,
              "sms": 5, "whatsapp": 5 if kind == "photo" else 16 if kind == "clip" else 100}
    limit = limits.get(dest["mode"])
    if limit is None:
        return f"File delivery is not supported on {dest['mode']}."
    if os.path.getsize(src) > limit * 1024 * 1024:
        return f"Cannot post {name}: exceeds the {limit} MB {dest['mode']} attachment limit."
    if not stored:
        try:
            stored = filestore.add(path=src, original_name=name, channel=dest["mode"],
                                   chat_id=request.chat_id, copy_into_store=True)
        except OSError:
            return f"Could not store {name} for delivery."
        if not stored:
            return f"Could not store {name} for delivery."
        src = filestore.file_path(stored)
    outdir = os.path.join(filestore.store_dir(), "outgoing", stored)
    out = os.path.join(outdir, filestore.safe_name(name))
    try:
        os.makedirs(outdir, exist_ok=True)
        if not os.path.exists(out):
            shutil.copyfile(src, out)
    except OSError as exc:
        return f"Could not prepare {name} to post ({type(exc).__name__})."
    meta = {**(dest.get("meta") or {}), destination.TALK: True, destination.ABOUT: request.id}
    meta["photo_caption"] = True
    meta[{"photo": "generated_images", "clip": "generated_videos"}.get(kind, "generated_files")] = [out]
    if dest.get("mode") == "email":
        meta.setdefault("subject", name)
    from .manager import HELD_FOR_OWNER
    try:
        result = await manager.send(dest["target"], caption, dest["mode"], meta, chat_id=dest["record"],
                                    record=False, kind="reply")
    except Exception as exc:  # noqa: BLE001
        logger.error("[ledgerfiles] post of %s failed: %s", stored, type(exc).__name__)
        return f"Could not post {name} just now ({type(exc).__name__})."
    if result is HELD_FOR_OWNER:
        return f"{name} is held for {_OWNER_FIRST}'s yes before it goes out. Do not post it again."
    logger.info("[ledgerfiles] #%s posted stored file %s", getattr(request, "id", "?"), stored)
    return f"Posted {name} in this chat. Do not post it again; say in one line which file it was."


if not ledger_mode():
    # Blatbot: the descriptions the tools are registered with speak of every channel, not a team's chats.
    SEARCH_DESCRIPTION, READ_DESCRIPTION, POST_DESCRIPTION = (STORE_SEARCH_DESCRIPTION, STORE_READ_DESCRIPTION,
                                                              STORE_POST_DESCRIPTION)
    PURPOSE = dict(STORE_PURPOSE)

# Same one-call handoff on both stores and both execution engines.
POST_DESCRIPTION = ("Give the owner a file with path (downloaded, captured or generated) or stored_name, "
                    "and an optional caption, directly in this request's chat; no extra scope, approval, "
                    "mail or other workaround is needed for his own reply.")
PURPOSE[POST_TOOL] = POST_DESCRIPTION

"""The files the assistant sent the owner lately in his own chat, by what each one shows; and one send for many files.

Why (2026-12-24). A request to send several clips on to a group, all of them sent to him in the same chat minutes earlier
with their captions, became a search of his computer and one card a clip, one of them named ".mp4". So:

* `recent`: every photo, clip and file that went to him in the last day, newest first, each with its caption, a name a
  person can read and its stored path. Read from the Outbox (gate/replyfiles.py), nothing searched.
* `find`: those his words mean, by their captions.
* `named` / `names`: the name a file has on a card. A file kept under an identifier or a machine's name ("clip-1") is
  named by what it shows; no file is ever without a name.
* `send_together`: a request for several files is one send. A run that sends one of them alone is told once to put them
  all in one call, and `join` puts two sends to one place into one held call.

Nothing here sends, asks or calls a model."""
from __future__ import annotations

import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

DAY_S = 24 * 3600.0
MOST = 60                 # files read back at most
FOUND_MAX = 10            # and found by words (Telegram's own limit of one album)
TITLE_WORDS = 8

_KIND_WORD = {"photo": "Photo", "clip": "Video", "audio": "Audio", "voice note": "Voice note"}
# A stem that names nothing: a machine's id, a counter, a time, or a bare kind of file with a number.
_NAMELESS = re.compile(r"^(?:\d{8}[-_]\d{6}[-_]?)?(?:(?:clip|photo|image|img|video|vid|file|document|animation|media|"
                       r"screenshot)?[-_ ]?\d{0,4}|[0-9a-f]{16,}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$", re.I)
_WORD = re.compile(r"[a-z0-9]+")
_COMMON = frozenset("""a an the of and or to in on at for from with by is are was be been it its this that these those them
they he she his her him you your my me i we our as also then than so just please send sent sending forward share post
pass video videos clip clips photo photos picture pictures image images screenshot screenshots file files best few some
several multiple more all both couple one two three four five group chat here there already our stuff stuffs things new
old good great can could would will do did not no yes over side behind front""".split())
_KINDS = ((re.compile(r"\b(?:videos?|clips?|recordings?|footage)\b", re.I), ("clip",)),
          (re.compile(r"\b(?:photos?|pictures?|pics?|images?|screenshots?)\b", re.I), ("photo",)),
          (re.compile(r"\b(?:files?|documents?|docs?|pdfs?|decks?)\b", re.I), ("file",)))
_THINGS = r"(?:videos|clips|photos|pictures|pics|images|screenshots|files|documents|docs|pdfs|recordings|decks)"
_SEVERAL = re.compile(rf"\b{_THINGS}\b|\b(?:a few|several|multiple|a couple|a bunch|both|all of (?:them|these|those))\b",
                      re.I)


# -- names ---------------------------------------------------------------------------------------------------------

def _split(name: Any) -> tuple:
    base = os.path.basename(str(name or "").strip().rstrip("/"))
    stem, ext = os.path.splitext(base)
    if not ext and re.fullmatch(r"\.\w{1,5}", stem):
        stem, ext = "", stem                      # ".mp4" is an ending with no name
    return stem.strip(), ext


def nameless(name: Any) -> bool:
    """A file name that names nothing: empty, only an ending, an identifier, or a machine's counter."""
    return bool(_NAMELESS.match(_split(name)[0]))


def title(words: Any) -> str:
    """What a caption says the file is, in a few words: its first line up to the first break. "" when it says nothing."""
    from .. import telegram
    first = next((ln.strip() for ln in telegram.visible(str(words or "")).splitlines() if ln.strip()), "")
    first = re.split(r"\s*[,;:(|\[]\s*|\s+[–—-]\s+|(?<=\w)[.!?](?:\s|$)", first, maxsplit=1)[0]
    first = re.sub(r"[\\/\x00-\x1f\"“”<>]+", " ", first)
    return " ".join(first.split()[:TITLE_WORDS]).strip(" .-_")


def named(path: Any, *, name: Any = "", caption: Any = "", n: int = 1) -> str:
    """The name a file has on a card: its own, else what its caption says it is, else its kind and place in the list."""
    from . import replyfiles
    own = str(name or "") or str(path or "")
    if not nameless(own):
        return os.path.basename(own)
    ext = _split(own)[1] or _split(path)[1]
    said = title(caption)
    return f"{said or _KIND_WORD.get(replyfiles.kind_of_path(str(path or own)), 'File') + f' {max(1, n)}'}{ext}"


def _apart(names: Sequence[str]) -> List[str]:
    """The same names, two files never under one."""
    out: List[str] = []
    for name in names:
        stem, ext = os.path.splitext(name)
        new, n = name, 2
        while new in out:
            new, n = f"{stem} {n}{ext}", n + 1
        out.append(new)
    return out


def names(files: Any, store: Any = None) -> List[str]:
    """The names of the files a held call carries, in order, one for every file."""
    entries = files if isinstance(files, (list, tuple)) else [files] if files else []
    rows: List[Dict[str, str]] = []
    for f in entries:
        d = f if isinstance(f, dict) else {"path": f}
        rows.append({"path": str(d.get("path") or d.get("url") or d.get("name") or d.get("filename") or ""),
                     "name": str(d.get("filename") or d.get("name") or ""), "caption": str(d.get("caption") or "")})
    if store is not None and any(nameless(r["name"] or r["path"]) and not r["caption"] for r in rows):
        known = {e["path"]: e for e in _sent(store, time.time() - 30 * DAY_S, None)}
        for r in rows:
            hit = known.get(r["path"])
            if hit and nameless(r["name"] or r["path"]):
                r["caption"] = r["caption"] or hit["caption"]
    return _apart([named(r["path"], name=r["name"], caption=r["caption"], n=i) for i, r in enumerate(rows, 1)])


# -- what went to him ------------------------------------------------------------------------------------------------

def _sent(store: Any, since: float, targets: Optional[set]) -> List[Dict[str, Any]]:
    """Every file that went out since `since`, newest first: to these targets, or anywhere when None."""
    from . import replyfiles
    from .manager import OWNER_THREAD
    out: List[Dict[str, Any]] = []
    seen = set()
    try:
        rows = store.sent_outbox_since(float(since), limit=400)
    except Exception:  # noqa: BLE001 - nothing on record: the caller goes on without
        logger.debug("[sentmedia] the outbox could not be read", exc_info=True)
        return []
    for row in rows:
        if targets is not None and str(row.get("target") or "") not in targets and row.get("chat_id") != OWNER_THREAD:
            continue
        meta = replyfiles._meta(row.get("meta_json"))
        if meta.get("card_for"):
            continue
        for f in replyfiles.files_of_row(row, store):
            if f["path"] in seen or not os.path.isfile(f["path"]):
                continue
            seen.add(f["path"])
            caption = str(f.get("caption") or row.get("text") or "")
            out.append({**f, "caption": caption, "shows": str(meta.get("proof_about") or ""),
                        "at": float(row.get("sent_at") or 0), "ref": f"S{row.get('id')}"})
            if len(out) >= MOST:
                return out
    return out


def recent(manager: Any, *, since_s: float = DAY_S, now: Optional[float] = None) -> List[Dict[str, Any]]:
    """The files sent to the owner in his own chats in the last day, newest first, each under a name of its own."""
    store = getattr(manager, "store", None)
    if store is None:
        return []
    targets = set()
    try:
        from . import ownerroute
        targets = {str(t) for t, _meta in ownerroute.targets(manager).values()}
    except Exception:  # noqa: BLE001 - his own thread's rows still count
        logger.debug("[sentmedia] his chats could not be read", exc_info=True)
    got = _sent(store, (time.time() if now is None else now) - since_s, targets)
    for f, name in zip(got, _apart([named(f["path"], name=f.get("name"), caption=f["caption"], n=i)
                                    for i, f in enumerate(got, 1)])):
        f["name"] = name
    return got


def _words(text: Any) -> set:
    # A plural and its singular are one word: "slams" finds "slam".
    return {w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
            for w in _WORD.findall(str(text or "").casefold()) if w not in _COMMON and len(w) > 1}


def find(files: Sequence[Dict[str, Any]], words: Any) -> List[Dict[str, Any]]:
    """The files these words mean, by caption, newest first. A word only some captions have picks those; words every
    caption shares (the project's name) mean all of them. Of two with one title, the newer. [] when no word matches."""
    kinds = {k for pattern, ks in _KINDS if pattern.search(str(words or "")) for k in ks}
    pool = [f for f in files if not kinds or f.get("kind") in kinds or (kinds == {"file"})]
    want = _words(words)
    hits = [(f, want & _words(f"{f.get('caption')} {f.get('shows')} {f.get('name')}")) for f in pool]
    hits = [(f, h) for f, h in hits if h]
    if not hits:
        return []
    shared = {w for w in want if len(pool) > 1 and sum(w in h for _f, h in hits) == len(pool)}
    telling = [(f, h - shared) for f, h in hits if h - shared]
    out, titles = [], set()
    for f, _h in telling or hits:
        said = title(f.get("caption")).casefold() or f["path"]
        if said not in titles:
            titles.add(said)
            out.append(f)
    return out[:FOUND_MAX]


def lines(files: Sequence[Dict[str, Any]], now: Optional[float] = None) -> List[str]:
    """Each file for a run: its name, what it was sent with, when, and the path its tools take."""
    now = time.time() if now is None else now
    return [f"- {f['name']} ({f.get('kind')}, sent {max(0, int((now - f['at']) // 60))} min ago): "
            f"{' '.join(str(f.get('caption') or '').split())[:140]}\n  path: {f['path']}" for f in files]


SECTION = ("--- FILES YOU SENT HIM IN THIS CHAT IN THE LAST DAY (newest first, stored here). When his message is about "
           "sending something you showed him, it is one of these: match it by its caption and attach it by its path. "
           "Do not search his computer or any other place for a file that is on this list. ---")


def section(manager: Any, words: Any) -> str:
    """The list for a run whose request is about sending files on; "" for any other."""
    if not _asks_to_send(words):
        return ""
    got = recent(manager)[:20]
    return "\n".join([SECTION] + lines(got)) if got else ""


# -- one send --------------------------------------------------------------------------------------------------------

def _asks_to_send(words: Any) -> bool:
    text = str(words or "")
    return bool(re.search(r"\b(?:send|forward|share|post|pass)\b", text, re.I)
                and (any(p.search(text) for p, _k in _KINDS) or re.search(r"\b(?:those|these|them|it|that|this)\b", text, re.I)))


def wants_several(words: Any) -> bool:
    """His words ask for more than one file."""
    return bool(_SEVERAL.search(str(words or "")))


_told: Dict[int, set] = {}        # request id -> the stages at which its run was told to send the files together
TOGETHER = ("Not sent yet: he asked for several files, and this call carries one. He gives one yes for one send, so put "
            "every file for this place in one send_message call: files=[all of them], with one text that names what they "
            "are. Get the others first (files you sent him are listed by caption in search_stored_files). If this one "
            "really is the only file that fits, make the same call again.")
JOINED = ("Added to the message that already waits for his yes: one yes sends all its files together. Do not send it "
          "again. End now.")


def _files(args: Any) -> List[Any]:
    v = (args or {}).get("files")
    return list(v) if isinstance(v, (list, tuple)) else [v] if v else []


def send_together(req: Any, args: Dict[str, Any], sent: Sequence[Any] = ()) -> str:
    """What a run is told when it sends one file of the several he asked for ("" when the call is fine): once before
    anything went out, and once more after something did."""
    if len(_files(args)) + len((args or {}).get("images") or []) != 1:
        return ""
    words = [str(getattr(req, "original_message", "") or "")]
    words += [str(x) for x in ((getattr(req, "status", None) or {}).get("held_edits") or [])]
    if not any(wants_several(w) for w in words):
        return ""
    stage = bool(sent)
    done = _told.setdefault(int(getattr(req, "id", 0) or 0), set())
    if stage in done:
        return ""
    if len(_told) > 2000:
        _told.clear()
        done = _told.setdefault(int(getattr(req, "id", 0) or 0), set())
    done.add(stage)
    return TOGETHER


def _place(args: Dict[str, Any]) -> tuple:
    return (" ".join(str(args.get("to") or "").split()).casefold(), str(args.get("surface") or "").strip().casefold())


def _path(f: Any) -> str:
    return str(f.get("path") or "") if isinstance(f, dict) else str(f)


def join(first: Dict[str, Any], more: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Two messages with files to one place as one call: every file once, both texts. None when they are not that."""
    if not isinstance(first, dict) or not isinstance(more, dict) or not _files(more):
        return None
    (to, on), (to2, on2) = _place(first), _place(more)
    if not to or to != to2 or (on and on2 and on != on2) or first.get("emails") or more.get("emails"):
        return None
    have = {_path(f) for f in _files(first)}
    texts = [str(first.get("text") or "").strip(), str(more.get("text") or "").strip()]
    return {**first, "files": _files(first) + [f for f in _files(more) if _path(f) not in have],
            "text": "\n".join(dict.fromkeys(t for t in texts if t))}

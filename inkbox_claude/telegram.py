"""Telegram as a Blatbot channel.

A Telegram **bot** (created with BotFather) is the counterpart here, not the owner's
own account: people message @<bot>, Telegram POSTs each update to this gateway's
``/telegram`` route, and replies go back through the Bot API. The same gate runs
as for iMessage or email, so a stranger's request still waits for the owner's yes.

Configuration (environment):
  TELEGRAM_BOT_TOKEN        from BotFather; absent means the channel is off
  TELEGRAM_WEBHOOK_SECRET   optional; generated and stored if unset. Telegram
                            echoes it in X-Telegram-Bot-Api-Secret-Token, which
                            is what proves an update really came from Telegram
  GATE_APPROVER_TELEGRAM_ID the owner's numeric Telegram user id (from @userinfobot)
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)

API = "https://api.telegram.org"
MAX_LENGTH = 4096           # Telegram's own per-message cap
CAPTION_MAX = 1024          # ... and its cap on a photo's caption
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
WEBHOOK_PATH = "/telegram"


def token() -> str:
    return (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()


def enabled() -> bool:
    return bool(token())


def approver_id() -> str:
    return str(os.getenv("GATE_APPROVER_TELEGRAM_ID") or "").strip()


def webhook_secret() -> str:
    """The shared secret Telegram echoes back on every update. Generated once
    and kept in the environment for this process if it was not configured."""
    s = (os.getenv("TELEGRAM_WEBHOOK_SECRET") or "").strip()
    if not s:
        s = secrets.token_urlsafe(24)
        os.environ["TELEGRAM_WEBHOOK_SECRET"] = s
        logger.info("[telegram] generated a webhook secret for this run; set TELEGRAM_WEBHOOK_SECRET to pin it")
    return s


# ---- shadow mode and the send guard ----------------------------------------------------------
# TELEGRAM_SHADOW=1: every Bot API call that would change anything in Telegram (send, react,
# typing, webhook) is appended to <INKBOX_CLAUDE_HOME>/shadow/telegram.jsonl instead of made, so an
# instance can run beside the live one on the same traffic and be compared. Reads still go out.
# A send guard (set by teamledger for an instance that answers only some people) is asked before
# any message, photo, file or reaction goes to a chat; it raises for a chat it does not allow.
_READ_PREFIXES = ("get",)
_send_guard: Optional[Callable[[str], bool]] = None


def shadow() -> bool:
    return (os.getenv("TELEGRAM_SHADOW") or "").strip().lower() in {"1", "true", "yes", "on"}


def is_read_method(method: str) -> bool:
    return method.startswith(_READ_PREFIXES)


def shadow_record(kind: str, row: Dict[str, Any], base: str = "") -> None:
    base = base or os.path.join(os.path.expanduser(os.getenv("INKBOX_CLAUDE_HOME") or "~/.inkbox-claude"), "shadow")
    try:
        os.makedirs(base, exist_ok=True)
        with open(os.path.join(base, f"{kind}.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.time(), **row}, ensure_ascii=False, default=str) + "\n")
    except OSError as exc:
        logger.warning("[telegram] shadow record failed: %s", exc)


def set_send_guard(fn: Optional[Callable[[str], bool]]) -> None:
    global _send_guard
    _send_guard = fn


class SendRefused(RuntimeError):
    pass


def check_send(chat_id: str, method: str) -> None:
    """Raise SendRefused when the guard does not allow this chat."""
    if (_send_guard is not None and method not in ("deleteWebhook", "setWebhook", "answerCallbackQuery")
            and not _send_guard(str(chat_id))):
        logger.warning("[telegram] %s to chat %s refused: not an allowed chat for this instance", method, chat_id)
        raise SendRefused(f"telegram {method} to chat {chat_id} refused for this instance")


def _intercept(method: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Shadow or guard a write call. Returns a stand-in result when the call must not be made."""
    if is_read_method(method):
        return None
    if shadow():
        shadow_record("telegram", {"method": method, "payload": payload})
        return {"message_id": 0, "shadow": True}
    check_send(str(payload.get("chat_id") or ""), method)
    return None


# At most three buttons side by side, and only labels a phone shows whole: how long the longest label of a row may be
# (the owner's phone showed five in a row as "Capture pr...").
ROW_FITS = {1: 1000, 2: 20, 3: 12}


def fit_rows(buttons: Any) -> list:
    """The same buttons in the same order, a row that is too wide for its labels going on as further rows."""
    out: list = []
    for row in buttons or []:
        cur: list = []
        for b in row:
            widest = max(len(str((x or {}).get("text") or "")) for x in cur + [b])
            if cur and widest > ROW_FITS.get(len(cur) + 1, 0):
                out.append(cur)
                cur = []
            cur.append(b)
        if len(cur) == 1 and out and len(out[-1]) == 3 and len(row) > 3 and max(
                len(str(b.get("text") or "")) for b in (out[-1][-1], cur[0])) <= ROW_FITS[2]:
            cur.insert(0, out[-1].pop())        # two and two, never one button alone under three
        if cur:
            out.append(cur)
    return out


def for_the_owner(payload: Dict[str, Any]) -> Dict[str, Any]:
    """The last guard on his own chat: none of the assistant's own prompts goes out in it (gate/plainout.py cleans
    every message before this; this stops a path that did not pass there)."""
    if not approver_id() or str(payload.get("chat_id") or "") != approver_id():
        return payload
    from .gate import plainout
    for key in ("text", "caption"):
        said = payload.get(key)
        if isinstance(said, str) and plainout.has_prompt(said):
            made = plainout.clean(said)
            logger.warning("[telegram] a run's own prompt was taken out of a message to the owner")
            payload = {**payload, key: made or "This message had nothing written for you."}
            payload.pop("entities", None)
            payload.pop("caption_entities", None)
    return payload


async def _call(method: str, payload: Dict[str, Any], timeout: float = 20.0) -> Dict[str, Any]:
    payload = no_quotes(method, payload)
    if isinstance(payload, dict):
        payload = for_the_owner(payload)
        rows = (payload.get("reply_markup") or {}).get("inline_keyboard") if isinstance(
            payload.get("reply_markup"), dict) else None
        if rows:
            payload = {**payload, "reply_markup": {**payload["reply_markup"], "inline_keyboard": fit_rows(rows)}}
    stand_in = _intercept(method, payload)
    if stand_in is not None:
        return stand_in
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(f"{API}/bot{token()}/{method}", json=payload)
        try:
            data = r.json()
        except ValueError:
            data = {}
    # The request URL carries the bot token, so an error names the method, the status and
    # Telegram's own description, never the URL (httpx's raise_for_status would print it).
    if r.status_code >= 400 or not data.get("ok"):
        raise RuntimeError(f"telegram {method} failed ({r.status_code}): "
                           f"{str(data.get('description') or '')[:200]}")
    return data.get("result") or {}


# Telegram turns any word ending in a real top-level domain into a web link, and ".md" (Moldova),
# ".py" (Paraguay), ".sh", ".io", ".ai" and more are real ones, so a file name in a reply opens a dead
# web address. A "code" entity marks a span as monospace text and is never linked. Real http(s) URLs
# and bare web domains (.com, .org ...) are left alone and still link.
_FILE_EXTS = (
    "md|py|sh|io|ai|js|ts|tsx|jsx|json|yaml|yml|toml|txt|csv|pdf|docx|xlsx|pptx|html|css|sql|log|env|"
    "cfg|ini|rs|go|rb|pl|so|cc|zip|tar|gz|png|jpg|jpeg|gif|svg|mp3|mp4|ipynb|conf|service|lock"
)
_FILE_TOKEN = re.compile(rf"(?<![\w@:/.-])(?:[\w~.-]+/)*[\w~-][\w~.-]*\.(?:{_FILE_EXTS})(?![\w/@-])", re.I)


def file_entities(text: str) -> list:
    """Telegram "code" entities (UTF-16 offsets) over every file name or path in the text."""
    out = []
    for m in _FILE_TOKEN.finditer(text):
        before = text[max(0, m.start() - 8):m.start()].lower()
        if "://" in text[max(0, m.start() - 3):m.start()] or before.endswith(("http://", "https://", "www.")):
            continue
        # not the middle of a URL: skip a match whose whitespace-delimited word holds "://"
        ws = text.rfind(" ", 0, m.start()) + 1
        ws = max(ws, text.rfind("\n", 0, m.start()) + 1)
        if "://" in text[ws:m.start()]:
            continue
        off = len(text[:m.start()].encode("utf-16-le")) // 2
        ln = len(m.group(0).encode("utf-16-le")) // 2
        out.append({"type": "code", "offset": off, "length": ln})
    return out


# ---- a quoted block on a card ----------------------------------------------------------------
# An ask card can carry one quoted block (the email that triggered it, askcard.py), marked in the
# text by QUOTE_START ... QUOTE_END. On Telegram it goes out as an expandable quote: a message
# entity over plain text, so nothing inside it is parsed as formatting and no character in it can
# change the card. The markers are characters from the Unicode private use area; any other copy of
# them is removed before sending.
QUOTE_START = "\ue000"
QUOTE_END = "\ue001"
_QUOTE_RE = re.compile("\ue000([^\ue000\ue001]*)\ue001")
_MIN_QUOTE = 80          # a quote cut shorter than this is left out instead


# ---- an ask card's own markup -----------------------------------------------------------------
# An ask card (askcard.py) is laid out with bold, italic and quoted blocks. They are marked in the
# text by private-use characters, so the text stays one plain string through the outbox, and only
# here become Telegram HTML (parse_mode=HTML), with every character of the text itself escaped.
# QUOTE_START ... QUOTE_END on a card is an expandable quote.
BOLD = ("", "")
ITALIC = ("", "")
BLOCK = ("", "")
CARD_MARKS = ""
# Other private-use characters askcard / ownertext use inside a card's text (never shown).
_HIDDEN = ""
# An email's own words on an ask card (askcard.py): shown as plain text like any message's words,
# marked only so the card keeps them whole (never cut, never split into parts, never folded away).
EMAIL = ("\ue00b", "\ue00c")
_HIDDEN = _HIDDEN + EMAIL[0] + EMAIL[1]
# An answer that shows emails (gate/cardspec.answer_checked): laid out with a card's marks, but not a card. It is
# never cut to one message: it continues in the messages under it, cut at paragraph ends (answer_parts).
ANSWER = "\ue010"
_HIDDEN = _HIDDEN + ANSWER
_TAGS = {BOLD[0]: "<b>", BOLD[1]: "</b>", ITALIC[0]: "<i>", ITALIC[1]: "</i>",
         # No quoted or collapsible block on anything sent (the owner, 2026-12-18: "i don't like these blue things
         # in general"): the marks of a block that older code may still write become nothing, the words stay plain.
         BLOCK[0]: "", BLOCK[1]: "", QUOTE_START: "", QUOTE_END: ""}
# A link on a card (gate/cardspec.link): LINK[0] address LINK[1] words LINK[2]. Only the words show.
LINK = ("\ue00d", "\ue00e", "\ue00f")
_LINK_RE = re.compile("\ue00d([^\ue00d\ue00e\ue00f]*)\ue00e([^\ue00d\ue00e\ue00f]*)\ue00f")
QUOTE_ENTITIES = ("blockquote", "expandable_blockquote")


def is_card(text: Any) -> bool:
    """Whether a text carries an ask card's markup (it then goes out as HTML)."""
    return any(c in str(text or "") for c in CARD_MARKS)


def to_html(text: str) -> str:
    """A card's text as Telegram HTML: the markup characters become tags, everything else is
    escaped, so no word in it (a draft, someone's message) can change how the card looks. A link
    (LINK) becomes an <a> with its words; a quoted block's marks become nothing."""
    import html as _html
    out = []
    pos = 0
    text = str(text or "")
    pieces: list = []
    for m in _LINK_RE.finditer(text):
        pieces.append(("text", text[pos:m.start()]))
        pieces.append(("link", (m.group(1), m.group(2))))
        pos = m.end()
    pieces.append(("text", text[pos:]))
    for kind, value in pieces:
        if kind == "link":
            url, words = value
            if re.match(r"^https?://", url.strip()):
                out.append(f'<a href="{_html.escape(url.strip(), quote=True)}">{_html.escape(words, quote=False)}</a>')
            else:
                out.append(_html.escape(words, quote=False))
            continue
        for piece in re.split("([\ue003-\ue008\ue000\ue001])", value):
            if piece in _TAGS:
                out.append(_TAGS[piece])
            elif piece:
                out.append(_html.escape(piece.translate({ord(c): None for c in _HIDDEN + "".join(LINK)}), quote=False))
    return "".join(out)


def no_quotes(method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """The one last guard of everything sent to Telegram: no quoted or collapsible block. A blockquote entity is
    dropped (its words stay, plain), a <blockquote> tag in HTML goes (its words stay)."""
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    for key in ("entities", "caption_entities"):
        if isinstance(out.get(key), list):
            kept = [e for e in out[key] if not (isinstance(e, dict) and e.get("type") in QUOTE_ENTITIES)]
            if kept:
                out[key] = kept
            else:
                out.pop(key, None)
    if str(out.get("parse_mode") or "").upper() == "HTML":
        for key in ("text", "caption"):
            if isinstance(out.get(key), str):
                out[key] = re.sub(r"<\s*/?\s*blockquote[^>]*>", "", out[key], flags=re.I)
    return out


def _u16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def visible(text: str) -> str:
    """The text as it reads, without the quote markers or a card's markup (a link reads as its words)."""
    text = str(text or "").replace(QUOTE_START, "").replace(QUOTE_END, "")
    if LINK[0] in text:
        text = _LINK_RE.sub(lambda m: m.group(2), text)
    if any(c in text for c in CARD_MARKS + _HIDDEN[1:]):
        text = text.translate({ord(c): None for c in CARD_MARKS + _HIDDEN[1:]})
    return text


def cut_words(text: str, units: int) -> str:
    """`text` cut to at most `units` UTF-16 units at a word boundary, ending with an ellipsis."""
    if _u16(text) <= units:
        return text
    room = max(0, units - 1)
    out = text[:room]
    while out and _u16(out) > room:
        out = out[:-1]
    head = re.split(r"\s+(?=\S*$)", out.rstrip(), maxsplit=1)[0]
    if len(head) >= len(out) // 2:
        out = head
    return out.rstrip(" \n,;:-") + "…"


def fit(text: str, limit: int = MAX_LENGTH) -> str:
    """The text with at most one quoted block, cut (or left out) so the whole fits in one message.
    Text without a quoted block comes back unchanged; stray markers are removed."""
    text = str(text or "")
    m = _QUOTE_RE.search(text)
    if not m:
        return visible(text)
    before, quote, after = visible(text[:m.start()]), m.group(1), visible(text[m.end():])
    over = _u16(before + quote + after) - limit
    if over > 0:
        keep = _u16(quote) - over
        if keep < _MIN_QUOTE:
            before, after = before.rstrip("\n"), after.lstrip("\n")
            return before + ("\n\n" + after if before and after else after)
        quote = cut_words(quote, keep)
    return before + QUOTE_START + quote + QUOTE_END + after


CARD_FIT = MAX_LENGTH - 96      # one card message, with a margin; a card over Telegram's cap is refused whole


def fit_card(text: str, limit: int = CARD_FIT) -> str:
    """A card that fits one message. A card is built to fit (askcard.py, readycard.py); one that still came out
    too long is never sent as it is, because Telegram refuses the whole message and nothing reaches him there.
    Its quoted blocks are cut first, longest first (what they quote is whole in the card's file), then its last
    paragraphs are left off at a paragraph end, with "…" as its last line. A cut never falls inside a marked
    span; if the marks cannot be kept whole the words go out plain, cut to fit."""
    text = str(text or "")
    over = _u16(visible(text)) - limit
    if over <= 0:
        return text
    while over > 0:
        quotes = [m for m in _QUOTE_RE.finditer(text) if _u16(m.group(1)) > _MIN_QUOTE]
        if not quotes:
            break
        m = max(quotes, key=lambda q: _u16(q.group(1)))
        cut = cut_words(m.group(1), max(_MIN_QUOTE, _u16(m.group(1)) - over - 2))
        if _u16(cut) >= _u16(m.group(1)):
            break
        text = text[:m.start(1)] + cut + text[m.end(1):]
        over = _u16(visible(text)) - limit
    if over <= 0:
        return text
    kept: list = []
    rest = ""
    for para in text.split("\n\n"):
        if kept and _u16(visible("\n\n".join(kept + [para]))) > limit - 3:
            rest = para
            break
        kept.append(para)
    out = "\n\n".join(kept)
    pairs = (BOLD, ITALIC, BLOCK, (QUOTE_START, QUOTE_END))
    whole = all(out.count(a) == out.count(b) for a, b in pairs)
    if not whole or _u16(visible(out)) > limit - 3:
        return cut_words(visible(text), limit)
    room = limit - _u16(visible(out)) - 2
    if rest and room >= limit // 2:
        # More than half the card would stay empty because one paragraph is larger than the room: its
        # opening, as plain words, rather than none of it. Otherwise the cut is at a paragraph end.
        return out + "\n\n" + cut_words(visible(rest), room)
    return out + "\n\n…"


def _cut_lines(para: str, limit: int) -> list:
    """One paragraph too long for a message, at line ends (a line too long for one, at word ends)."""
    out: list = []
    cur = ""
    for line in para.split("\n"):
        while _u16(visible(line)) > limit:
            head = line[:limit]
            cut = head.rfind(" ")
            head = head[:cut] if cut > limit // 2 else head
            if cur:
                out.append(cur)
                cur = ""
            out.append(head)
            line = line[len(head):].lstrip(" ")
        joined = cur + "\n" + line if cur else line
        if cur and _u16(visible(joined)) > limit:
            out.append(cur)
            cur = line
        else:
            cur = joined
    if cur:
        out.append(cur)
    return out


def answer_parts(text: str, limit: int = CARD_FIT) -> list:
    """An answer that shows emails as the messages it goes in: as much as fits in each, cut at paragraph ends (a
    paragraph longer than a message at line ends). Every part keeps its marks whole and is laid out as HTML; never a
    file, never a quoted block."""
    body = str(text or "").replace(ANSWER, "").strip()
    paras: list = []
    for para in body.split("\n\n"):
        paras.extend(_cut_lines(para, limit) if _u16(visible(para)) > limit else [para])
    parts: list = []
    cur = ""
    for para in paras:
        joined = cur + "\n\n" + para if cur else para
        if cur and _u16(visible(joined)) > limit:
            parts.append(cur)
            cur = para
        else:
            cur = joined
    if cur.strip():
        parts.append(cur)
    out = []
    for part in parts:
        for a, b in (BOLD, ITALIC):
            if part.count(a) != part.count(b):
                part = part.replace(a, "").replace(b, "")
        out.append(ANSWER + part)
    return out


def render(text: str) -> Tuple[str, list]:
    """(plain text, entities) for a text with a quoted block's marks: the block's words as plain lines (no quoted
    block is ever sent). File names keep their "code" entities."""
    clean = visible(str(text or ""))
    return clean, file_entities(clean)


def chunks(text: str, markdown: bool = False) -> list:
    """A text cut at Telegram's length cap on line breaks, as send_message sends it. A text with a
    quoted block is fitted to one message first (its quote cut or left out). An ask card is built
    to fit one message and is never cut (askcard.py)."""
    if ANSWER in str(text or ""):
        return answer_parts(str(text).strip())
    if is_card(text):
        fitted = fit_card(str(text).strip())
        if is_card(fitted) or not fitted.strip():
            return [fitted] if fitted.strip() else []
        text = fitted                   # its marks could not be kept whole: plain words, cut to fit
    text = fit((text or "").strip())
    if _QUOTE_RE.search(text):
        return [text]
    if markdown:
        from . import tgformat
        return tgformat.split(text)
    out = []
    while len(text) > MAX_LENGTH:
        cut = text.rfind("\n", 0, MAX_LENGTH)
        cut = cut if cut > MAX_LENGTH // 2 else MAX_LENGTH
        out.append(text[:cut])
        text = text[cut:].lstrip()
    if text:
        out.append(text)
    return out


async def send_message(chat_id: str, text: str, buttons: Optional[list] = None, *,
                       silent: bool = False, html: bool = False, reply_to: Optional[str] = None,
                       markdown: bool = True) -> Optional[str]:
    """One message to a chat, split at Telegram's length cap on line breaks. Returns the
    message id of its first part (kept on the outbox row, so a reply to it can be traced).
    With `buttons` (rows of {"text", "callback_data"}), they go under the last part, and
    that part's id is returned instead: it is the card a tap and an edit refer to. A silent
    message arrives without a sound (a low-importance notice)."""
    parts = chunks(text, markdown=markdown)
    if not parts:
        return None
    first: Optional[str] = None
    last: Optional[str] = None
    for n, part in enumerate(parts):
        if is_card(part) or ANSWER in part:
            payload = {"chat_id": chat_id, "text": to_html(part), "parse_mode": "HTML",
                       "disable_web_page_preview": True}
        else:
            part, ents = formatted(part, markdown=markdown)
            payload = {"chat_id": chat_id, "text": part, "disable_web_page_preview": True}
            if ents:
                payload["entities"] = ents
        if silent:
            payload["disable_notification"] = True
        if reply_to and n == 0:
            payload["reply_parameters"] = {"message_id": int(reply_to), "allow_sending_without_reply": True}
        if buttons and n == len(parts) - 1:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        try:
            result = await _call("sendMessage", payload)
        except RuntimeError as exc:
            if "entit" not in str(exc).lower() and "parse" not in str(exc).lower():
                raise
            # Telegram refused the formatting: the same words, clean, with no formatting (never raw symbols).
            payload.pop("entities", None)
            if payload.pop("parse_mode", None):
                payload["text"] = visible(part)
            result = await _call("sendMessage", payload)
        if isinstance(result, dict) and result.get("message_id"):
            last = str(result["message_id"])
            if first is None:
                first = last
    return last if buttons else first


def formatted(text: str, *, markdown: bool = True) -> Tuple[str, list]:
    """(plain text, entities) for one non-card message: its Markdown and tags rendered (tgformat.py), file names
    as code where nothing else formats them. A text with the quoted-block marker keeps its own rendering, and
    exact words (markdown=False) go as written."""
    if not markdown or _QUOTE_RE.search(str(text or "")):
        return render(text)
    from . import tgformat
    clean, ents = tgformat.format_text(visible(text))
    taken = [(e["offset"], e["offset"] + e["length"]) for e in ents]
    for f in file_entities(clean):
        if not any(a < f["offset"] + f["length"] and f["offset"] < b for a, b in taken):
            ents.append(f)
    return clean, sorted(ents, key=lambda e: (e["offset"], -e["length"]))


def _html_entities(text: str) -> Tuple[str, list]:
    from .gate import replystyle
    return replystyle.entities(visible(text))


async def edit_message(chat_id: str, message_id: str, text: str, buttons: Optional[list] = None, *,
                       html: bool = False) -> None:
    """Replace one message's text. Without `buttons` its buttons are dropped (a card that has been
    answered); with them they are replaced (a card opened or folded by its Details button). A
    quoted block in it stays an expandable quote, cut further if the outcome line needs the room.
    An ask card is edited as HTML (its outcome line appended to it is escaped like the rest)."""
    if is_card(text):
        text = fit_card(text)
    if is_card(text):
        payload = {"chat_id": str(chat_id), "message_id": int(message_id), "text": to_html(text),
                   "parse_mode": "HTML", "disable_web_page_preview": True,
                   "reply_markup": {"inline_keyboard": buttons or []}}
        try:
            await _call("editMessageText", payload)
        except RuntimeError as exc:
            if "message is not modified" not in str(exc):
                raise
        return
    clean, ents = formatted(fit(text))
    if len(clean) > MAX_LENGTH:
        clean, ents = clean[:MAX_LENGTH], file_entities(clean[:MAX_LENGTH])
    payload = {"chat_id": str(chat_id), "message_id": int(message_id), "text": clean,
               "disable_web_page_preview": True, "reply_markup": {"inline_keyboard": buttons or []}}
    if ents:
        payload["entities"] = ents
    try:
        await _call("editMessageText", payload)
    except RuntimeError as exc:
        if "message is not modified" not in str(exc):
            raise


async def edit_buttons(chat_id: str, message_id: str, buttons: Optional[list]) -> None:
    """Replace only the buttons under one message (a photo's caption is left exactly as it is)."""
    try:
        await _call("editMessageReplyMarkup", {"chat_id": str(chat_id), "message_id": int(message_id),
                                               "reply_markup": {"inline_keyboard": buttons or []}})
    except RuntimeError as exc:
        if "message is not modified" not in str(exc):
            raise


async def edit_caption(chat_id: str, message_id: str, caption: str, buttons: Optional[list] = None) -> None:
    """Replace a photo's or clip's caption (and its buttons: none when `buttons` is empty)."""
    payload = {"chat_id": str(chat_id), "message_id": int(message_id), "caption": cut_words(caption, CAPTION_MAX),
               "reply_markup": {"inline_keyboard": buttons or []}}
    try:
        await _call("editMessageCaption", payload)
    except RuntimeError as exc:
        if "message is not modified" not in str(exc):
            raise


async def answer_tap(callback_id: str, text: str = "") -> None:
    """Acknowledge a button tap (Telegram shows `text` as a short notice on the owner's screen)."""
    await _call("answerCallbackQuery", {"callback_query_id": str(callback_id), "text": text[:190]})


# ---- pictures that Telegram would refuse as photos -------------------------------------------------
# Telegram takes a photo only when width / height and height / width are at most 20, width + height is at
# most 10000 and the file is at most 10 MB. A picture outside them (a thin toolbar strip, a very tall page)
# is not refused, not cropped or stretched and not sent as a file: it is set on a plain canvas with margins
# (scaled down only when the size limits need it) and that new temporary file goes out as the photo.
PHOTO_RATIO_MAX = 20
PHOTO_SUM_MAX = 10000
PHOTO_BYTES_MAX = 10 * 1024 * 1024


def photo_fits(width: int, height: int, size: int) -> bool:
    """Whether a picture of this size is a valid Telegram photo as it is."""
    if width < 1 or height < 1:
        return False
    return (width / height <= PHOTO_RATIO_MAX and height / width <= PHOTO_RATIO_MAX
            and width + height <= PHOTO_SUM_MAX and size <= PHOTO_BYTES_MAX)


def fitted_photo(path: Any) -> Optional[Any]:
    """None when the picture is already a valid photo (or cannot be read: it then goes as it is); otherwise
    the path of a new temporary PNG (or JPEG, when the PNG is too big) holding the whole picture, never
    cropped or stretched, centred on a white canvas with margins. The caller deletes it after the send."""
    import os
    import tempfile
    from pathlib import Path as _P
    try:
        from PIL import Image
        src = _P(str(path))
        size = src.stat().st_size
        with Image.open(src) as opened:
            opened.load()
            img = opened.copy()
    except Exception:  # noqa: BLE001 -- not a picture PIL reads; Telegram gets to decide
        return None
    w, h = img.size
    if photo_fits(w, h, size):
        return None
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        img = img.convert("RGBA")
        flat = Image.new("RGB", img.size, "white")
        flat.paste(img, mask=img.split()[-1])
        img = flat
    else:
        img = img.convert("RGB")

    def canvas_for(pw: int, ph: int) -> Tuple[int, int, int]:
        margin = max(12, round(max(pw, ph) * 0.04))
        cw, ch = pw + 2 * margin, ph + 2 * margin
        # a canvas well inside the shape limits, so the photo is never a sliver itself
        ch = max(ch, -(-cw // 4))
        cw = max(cw, -(-ch // 4))
        return cw, ch, margin

    scale = 1.0
    for _ in range(60):
        pw, ph = max(1, round(w * scale)), max(1, round(h * scale))
        cw, ch, margin = canvas_for(pw, ph)
        if cw + ch <= PHOTO_SUM_MAX - 100:
            break
        scale *= 0.9
    shown = img if (pw, ph) == (w, h) else img.resize((pw, ph), Image.LANCZOS)
    for _ in range(12):
        cw, ch, margin = canvas_for(shown.width, shown.height)
        canvas = Image.new("RGB", (cw, ch), "white")
        canvas.paste(shown, ((cw - shown.width) // 2, (ch - shown.height) // 2))
        fd, name = tempfile.mkstemp(prefix="blatbot-photo-", suffix=".png")
        os.close(fd)
        canvas.save(name, "PNG", optimize=True)
        if os.path.getsize(name) <= PHOTO_BYTES_MAX - 4096:
            return _P(name)
        canvas.save(name, "JPEG", quality=88)
        if os.path.getsize(name) <= PHOTO_BYTES_MAX - 4096:
            return _P(name)
        os.unlink(name)
        shown = shown.resize((max(1, round(shown.width * 0.8)), max(1, round(shown.height * 0.8))), Image.LANCZOS)
    return None


def _why(exc: BaseException) -> str:
    """What to log or record about a failed send: our own RuntimeError texts name the method, the status and
    Telegram's description (never the URL, which carries the token); anything else, only its type."""
    return str(exc)[:300] if type(exc) is RuntimeError else type(exc).__name__


def _document_name(p: Any, caption: str = "") -> str:
    """The file name a document goes under: its own, unless that is a hash (the kept copy of a proof), then one
    made from its caption."""
    if caption and re.fullmatch(r"[0-9a-fA-F]{16,}", p.stem):
        words = re.sub(r"[^\w ()-]+", " ", caption, flags=re.U).split()
        base = "-".join(words)[:60].strip("-")
        if base:
            return base + p.suffix
    return p.name


async def send_photo(chat_id: str, path: str, caption: str = "", buttons: Optional[list] = None) -> Optional[int]:
    """One local image as a Telegram photo (one outside Telegram's photo limits is fitted onto a canvas first,
    fitted_photo; a picture never goes as a file to download).
    With `buttons` (rows of {"text", "callback_data"}) they go under the photo itself.
    Returns the message id when Telegram gives one."""
    from pathlib import Path as _P
    p = _P(path)
    after = ""
    if caption:
        from .gate import replystyle
        if len(replystyle.plain(caption)) > CAPTION_MAX:
            # Telegram caps a caption. It is never cut to fit (it used to lose everything past 1000
            # characters, silently): the photo goes alone and its words follow whole, right under it.
            caption, after = "", caption
    shadowed = {"chat_id": str(chat_id), "path": str(path), "caption": caption}
    if buttons:
        shadowed["reply_markup"] = {"inline_keyboard": buttons}
    if _intercept("sendPhoto", shadowed) is not None:
        if after:
            await send_message(str(chat_id), after, html=True)
        return None
    tmp = fitted_photo(p)
    try:
        data = (tmp or p).read_bytes()
        form = {"chat_id": str(chat_id)}
        if caption:
            form["caption"], entities = replystyle.entities(caption)
            if entities:
                form["caption_entities"] = json.dumps(entities)
        if buttons:
            form["reply_markup"] = json.dumps({"inline_keyboard": fit_rows(buttons)})
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post(f"{API}/bot{token()}/sendPhoto", data=form, files={"photo": (p.name, data)})
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400 or not body.get("ok"):
            # A picture is never sent as a file to download: the reason is logged and the send fails.
            reason = f"telegram sendPhoto failed ({r.status_code}): {str(body.get('description') or '')[:200]}"
            logger.warning("[telegram] %s", reason)
            raise RuntimeError(reason)
        try:
            sent = int(body["result"]["message_id"])
        except (KeyError, TypeError, ValueError):
            sent = None
    finally:
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass
    if after:
        await send_message(str(chat_id), after, html=True)
    return sent


async def send_document(chat_id: str, path: str, caption: str = "") -> Optional[int]:
    """Send a finished file as a document, preserving its filename and bytes (with its caption when
    given). Returns the message id when Telegram gives one."""
    from pathlib import Path
    p = Path(path)
    if p.is_symlink() or not p.is_file() or p.stat().st_size > 10 * 1024 * 1024:
        raise ValueError("Document must be a regular file at most 10 MB")
    payload = {"chat_id": str(chat_id), "path": str(path)}
    if caption:
        payload["caption"] = caption
    if _intercept("sendDocument", payload) is not None:
        return None
    form = {"chat_id": str(chat_id)}
    if caption:
        from .gate import replystyle
        form["caption"], entities = replystyle.entities(caption)
        if entities:
            form["caption_entities"] = json.dumps(entities)
    async with httpx.AsyncClient(timeout=60.0) as client:
        r = await client.post(f"{API}/bot{token()}/sendDocument", data=form,
                              files={"document": (_document_name(p, caption), p.read_bytes())})
        if r.status_code >= 400 or not r.json().get("ok"):
            raise RuntimeError(f"Telegram could not send the document ({r.status_code})")
        try:
            return int(r.json()["result"]["message_id"])
        except (KeyError, TypeError, ValueError):
            return None


ALBUM_MAX = 10              # Telegram's cap on the photos and videos of one album (sendMediaGroup)


async def send_album(chat_id: str, items: list) -> Tuple[List[Optional[int]], Dict[int, str]]:
    """Photos and clips that belong together, in order, each with its own caption: one album (sendMediaGroup,
    2 to 10 of them). Telegram puts no buttons on an album, so the caller sends them on a message of its own.
    Telegram refuses a whole album when one of its files is bad, so a refused album goes again one by one,
    and only the ones that cannot go are lost. Returns (message id per item or None, {index: why it failed})."""
    from pathlib import Path as _P
    from .gate import replystyle
    items = [dict(i) for i in items or []]
    ids: List[Optional[int]] = [None] * len(items)
    failed: Dict[int, str] = {}
    if 2 <= len(items) <= ALBUM_MAX:
        media, paths, shadowed = [], [], []
        for n, item in enumerate(items):
            kind = "video" if item.get("kind") == "clip" else "photo"
            entry: Dict[str, Any] = {"type": kind, "media": f"attach://f{n}"}
            caption = str(item.get("caption") or "")
            if caption:
                entry["caption"], entities = replystyle.entities(caption)
                if entities:
                    entry["caption_entities"] = entities
            if kind == "video":
                entry["supports_streaming"] = True
            media.append(entry)
            shadowed.append({"type": kind, "path": str(item.get("path")), "caption": caption})
            paths.append(_P(str(item["path"])))
        if _intercept("sendMediaGroup", {"chat_id": str(chat_id), "media": shadowed}) is not None:
            return ids, failed
        fitted: list = []
        try:
            # A picture Telegram would refuse as a photo is fitted onto a canvas here, so it never breaks the album.
            sources = []
            for item, p in zip(items, paths):
                tmp = fitted_photo(p) if item.get("kind") != "clip" else None
                if tmp is not None:
                    fitted.append(tmp)
                sources.append(tmp or p)
            upload = {f"f{n}": (p.name, src.read_bytes()) for n, (p, src) in enumerate(zip(paths, sources))}
            async with httpx.AsyncClient(timeout=120.0) as client:
                r = await client.post(f"{API}/bot{token()}/sendMediaGroup",
                                      data={"chat_id": str(chat_id), "media": json.dumps(media)}, files=upload)
            try:
                body = r.json() if r.content else {}
            except ValueError:
                body = {}
            if r.status_code < 400 and body.get("ok"):
                sent = body.get("result") or []
                for n in range(len(items)):
                    try:
                        ids[n] = int(sent[n]["message_id"])
                    except (IndexError, KeyError, TypeError, ValueError):
                        ids[n] = None
                return ids, failed
            logger.warning("[telegram] sendMediaGroup answered %s: %s; its items go one by one", r.status_code,
                           str(body.get("description") or "")[:200])
        except (OSError, ValueError, httpx.HTTPError) as exc:
            logger.warning("[telegram] the album could not be sent (%s); its items go one by one",
                           type(exc).__name__)
        finally:
            for tmp in fitted:
                try:
                    tmp.unlink()
                except OSError:
                    pass
    for n, item in enumerate(items):
        try:
            if item.get("kind") == "clip":
                ids[n] = await send_video(str(chat_id), str(item["path"]), caption=str(item.get("caption") or ""))
            else:
                ids[n] = await send_photo(str(chat_id), str(item["path"]), caption=str(item.get("caption") or ""))
        except Exception as exc:  # noqa: BLE001 -- one bad picture never sinks the rest
            failed[n] = _why(exc)
            logger.warning("[telegram] an album item could not be sent: %s", _why(exc))
    return ids, failed


# ---- emoji reactions -------------------------------------------------------------------------
# Telegram lets a bot react with these (the free set). Compared without the emoji variation selector.
REACTIONS = set(
    "\U0001F44D \U0001F44E \u2764 \U0001F525 \U0001F970 \U0001F44F \U0001F601 \U0001F914 \U0001F92F \U0001F631 "
    "\U0001F622 \U0001F389 \U0001F929 \U0001F64F \U0001F44C \U0001F54A \U0001F921 \U0001F60D \U0001F433 \U0001F4AF "
    "\U0001F923 \u26A1 \U0001F3C6 \U0001F494 \U0001F928 \U0001F610 \U0001F4CB \U0001F60E \U0001F440 \U0001F648 "
    "\U0001F607 \U0001F91D \U0001FAE1 \U0001F5FF \U0001F192 \U0001F984 \U0001F618 \U0001F917 \U0001F913 \U0001F47B "
    "\U0001F62D \U0001F4A9 \U0001F91D".split()
) - {"\U0001F4CB"}
INBOUND: Dict[str, str] = {}      # chat id -> message id of the latest message people sent there


def remember_inbound(chat_id: str, message_id: str) -> None:
    if chat_id and message_id:
        INBOUND[str(chat_id)] = str(message_id)
        if len(INBOUND) > 2000:
            INBOUND.pop(next(iter(INBOUND)))


def clean_reaction(emoji: str) -> str:
    """The emoji Telegram accepts, or raises ValueError listing what is allowed."""
    e = (emoji or "").strip().replace("\ufe0f", "")
    if e not in REACTIONS:
        raise ValueError("Telegram only allows these reactions: " + " ".join(sorted(REACTIONS)))
    return e


async def react(chat_id: str, message_id: str, emoji: str) -> None:
    """Put an emoji reaction on one message (setMessageReaction); an empty emoji clears it."""
    reaction = [{"type": "emoji", "emoji": clean_reaction(emoji)}] if emoji else []
    if _intercept("setMessageReaction", {"chat_id": str(chat_id), "message_id": message_id, "reaction": reaction}) is not None:
        return
    async with httpx.AsyncClient(timeout=20.0) as client:
        r = await client.post(f"{API}/bot{token()}/setMessageReaction",
                              json={"chat_id": str(chat_id), "message_id": int(message_id), "reaction": reaction})
        if r.status_code >= 400 or not r.json().get("ok"):
            raise RuntimeError(f"telegram setMessageReaction failed: {r.text[:200]}")


async def send_typing(chat_id: str) -> None:
    """The "typing..." indicator; it lapses after ~5 s, so it is re-sent."""
    await _call("sendChatAction", {"chat_id": chat_id, "action": "typing"}, timeout=10.0)


async def remember_username(me: Dict[str, Any]) -> None:
    """Keep the bot's own @name, so a group mention can be recognised."""
    if me.get("username"):
        os.environ["TELEGRAM_BOT_USERNAME"] = str(me["username"])
    if me.get("first_name"):
        os.environ["TELEGRAM_BOT_NAME"] = str(me["first_name"])


async def set_webhook(public_url: str) -> Dict[str, Any]:
    """Point Telegram at this gateway. Called at startup once the tunnel is up."""
    url = public_url.rstrip("/") + WEBHOOK_PATH
    await _call("setWebhook", {"url": url, "secret_token": webhook_secret(),
                               "allowed_updates": ["message", "edited_message", "callback_query"],
                               "drop_pending_updates": False})
    me = await _call("getMe", {})
    await remember_username(me)
    logger.info("[telegram] webhook set: %s -> @%s", url, me.get("username") or "?")
    return me


async def get_me() -> Dict[str, Any]:
    """The bot's own identity; also kept for @mention matching (remember_username)."""
    me = await _call("getMe", {})
    await remember_username(me)
    return me


def poll_enabled() -> bool:
    """TELEGRAM_POLL=1: take updates by long polling (getUpdates) instead of a webhook, for an
    instance with no public URL. Never in shadow mode: one poller per bot token at a time, and
    the token belongs to the deployment being shadowed."""
    return enabled() and not shadow() and (os.getenv("TELEGRAM_POLL") or "").strip().lower() in {"1", "true", "yes", "on"}


async def get_updates(offset: int, timeout_s: int = 50) -> list:
    async with httpx.AsyncClient(timeout=timeout_s + 20) as client:
        r = await client.post(f"{API}/bot{token()}/getUpdates",
                              json={"offset": offset, "timeout": timeout_s,
                                    "allowed_updates": ["message", "edited_message", "callback_query"]})
        data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"telegram getUpdates failed: {str(data.get('description'))[:200]}")
    return list(data.get("result") or [])


def _names_the_bot(text: str, msg: Dict[str, Any]) -> bool:
    """Was this group message aimed at the bot? Its @username, its plain name as a word
    (people type "blatbot, do x", not the handle), a slash command, or a reply to something
    the bot itself said."""
    low = text.lower()
    handle = (os.getenv("TELEGRAM_BOT_USERNAME") or "").lstrip("@").lower()
    if handle and f"@{handle}" in low:
        return True
    if text.startswith("/"):
        return True
    reply_to = (msg.get("reply_to_message") or {}).get("from") or {}
    if reply_to.get("is_bot") and str(reply_to.get("username") or "").lower() == handle:
        return True
    for name in (os.getenv("TELEGRAM_BOT_NAME") or "", handle):
        name = name.strip().lower()
        if name and re.search(r"\b" + re.escape(name) + r"\b", low):
            return True
    return False


_MENTION = re.compile(r"(?<![\w@])@([A-Za-z][A-Za-z0-9_]{2,31})")
_SLASH_TARGET = re.compile(r"(?<!\w)/\w{1,32}@([A-Za-z][A-Za-z0-9_]{2,31})")


def names_blatbot(text: str) -> bool:
    """The text itself calls Blatbot: its @username, or its plain name as a word. A reply
    to one of Blatbot's messages or a slash command is not a call by name."""
    low = text.lower()
    handle = (os.getenv("TELEGRAM_BOT_USERNAME") or "").lstrip("@").lower()
    if handle and f"@{handle}" in low:
        return True
    for name in (os.getenv("TELEGRAM_BOT_NAME") or "", handle):
        name = name.strip().lower()
        if name and re.search(r"\b" + re.escape(name) + r"\b", low):
            return True
    return False


def for_other_bot(text: str) -> bool:
    """Is this message plainly aimed at a different bot? It @mentions another bot's handle
    (Telegram bot usernames always end in "bot") and never calls Blatbot by handle or name.
    Deterministic on purpose: it must hold when every judgment service is down. It holds
    even when the message is a reply to something Blatbot said, because typing another
    bot's @handle in that reply is the person choosing who to talk to."""
    handle = (os.getenv("TELEGRAM_BOT_USERNAME") or "").lstrip("@").lower()
    others = [m for m in _MENTION.findall(text or "") + _SLASH_TARGET.findall(text or "")
              if m.lower().endswith("bot") and m.lower() != handle]
    return bool(others) and not names_blatbot(text)


_MIME_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/heic": ".heic",
             "image/gif": ".gif", "application/pdf": ".pdf", "text/csv": ".csv", "text/plain": ".txt"}


def media_of(msg: Dict[str, Any]) -> list:
    """The readable files on one message: its photo (largest size) and/or document."""
    out = []
    photos = [p for p in (msg.get("photo") or []) if isinstance(p, dict) and p.get("file_id")]
    if photos:
        best = max(photos, key=lambda p: int(p.get("width") or 0) * int(p.get("height") or 0))
        out.append({"kind": "photo", "file_id": best["file_id"],
                    "file_unique_id": best.get("file_unique_id") or best["file_id"],
                    "name": "photo.jpg", "size": int(best.get("file_size") or 0)})
    doc = msg.get("document")
    if isinstance(doc, dict) and doc.get("file_id"):
        name = str(doc.get("file_name") or "file")
        if "." not in name:
            name += _MIME_EXT.get(str(doc.get("mime_type") or ""), "")
        out.append({"kind": "file", "file_id": doc["file_id"],
                    "file_unique_id": doc.get("file_unique_id") or doc["file_id"],
                    "name": name, "size": int(doc.get("file_size") or 0)})
    return out


def _display(frm: Dict[str, Any]) -> str:
    name = " ".join(str(frm.get(k) or "").strip() for k in ("first_name", "last_name")).strip()
    return name or str(frm.get("username") or "")


# What kind of thing a replied-to message is, from the field Telegram puts its content in (first match).
_REPLY_KINDS = (("video", "clip"), ("animation", "clip"), ("video_note", "clip"), ("photo", "photo"),
                ("voice", "voice note"), ("audio", "audio"), ("sticker", "sticker"), ("document", "file"),
                ("poll", "poll"), ("location", "location"), ("contact", "contact"))


def kind_of_message(msg: Dict[str, Any]) -> str:
    """"clip", "photo", "file", "voice note", ... or "text": what one Telegram message is."""
    for key, kind in _REPLY_KINDS:
        if msg.get(key):
            return kind
    return "text"


def reply_of(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The message this one replies to, as Telegram attached it: its words or caption whole, who sent
    it, when, what kind of thing it is (a clip has no file to read here, but it is still a clip), and
    the part of it the person quoted, when they quoted one (Telegram's reply quote)."""
    r = msg.get("reply_to_message")
    if not isinstance(r, dict):
        return None
    frm = r.get("from") or {}
    quote = msg.get("quote") if isinstance(msg.get("quote"), dict) else {}
    return {"message_id": str(r.get("message_id") or ""), "name": _display(frm),
            "from_id": str(frm.get("id") or ""), "username": str(frm.get("username") or ""),
            "is_bot": bool(frm.get("is_bot")), "date": _unix(r.get("date")),
            "text": str(r.get("text") or r.get("caption") or "").strip(), "media": media_of(r),
            "kind": kind_of_message(r), "quote": str(quote.get("text") or "").strip()}


async def download(file_id: str) -> bytes:
    """One file's bytes through the Bot API (bots may download up to 20 MB). The URL
    carries the token, so it is never logged."""
    info = await _call("getFile", {"file_id": file_id})
    path = info.get("file_path")
    if not path:
        raise RuntimeError("telegram gave no file path")
    async with httpx.AsyncClient(timeout=120.0) as client:
        r = await client.get(f"{API}/file/bot{token()}/{path}")
        if r.status_code >= 400:
            raise RuntimeError(f"telegram file download failed ({r.status_code})")
        return r.content


def parse_update(update: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What the gateway needs from one message update, or None when there is nothing
    to act on. In a group the bot now sees every message (privacy mode off), so the
    dict says whether this one was actually addressed to it. A photo or file with no
    caption is a message too: its `media` is read before anything acts on it."""
    msg = update.get("message") or update.get("edited_message") or {}
    chat = msg.get("chat") or {}
    frm = msg.get("from") or {}
    text = str(msg.get("text") or msg.get("caption") or "").strip()
    chat_id = str(chat.get("id") or "")
    media = media_of(msg)
    if not chat_id or (not text and not media):
        return None
    name = " ".join(str(frm.get(k) or "").strip() for k in ("first_name", "last_name")).strip()
    if not name:
        name = str(frm.get("username") or "")
    kind = str(chat.get("type") or "private")
    is_group = kind in ("group", "supergroup")
    other_bot = is_group and for_other_bot(text)
    addressed = not is_group or (not other_bot and _names_the_bot(text, msg))
    return {"update_id": str(update.get("update_id") or ""),
            "message_id": str(msg.get("message_id") or ""),
            "chat_id": chat_id, "from_id": str(frm.get("id") or ""), "name": name, "text": text,
            "is_group": is_group, "group_title": str(chat.get("title") or ""), "addressed": addressed,
            "for_other_bot": other_bot,
            "username": str(frm.get("username") or ""), "is_bot": bool(frm.get("is_bot")),
            "media": media, "reply_to": reply_of(msg),
            # Unix seconds the message was sent (or last edited); 0 when Telegram gave none.
            "date": _unix(msg.get("edit_date") or msg.get("date"))}


def _unix(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def parse_new_members(update: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The people just added to a group (Telegram's new_chat_members service message,
    which carries no text and so is not a parse_update message), or None when this
    update is not that."""
    msg = update.get("message") or {}
    joined = msg.get("new_chat_members") or []
    chat = msg.get("chat") or {}
    if not joined or not chat.get("id"):
        return None
    members = []
    for m in joined:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        name = " ".join(str(m.get(k) or "").strip() for k in ("first_name", "last_name")).strip()
        members.append({"id": str(m["id"]), "name": name or str(m.get("username") or ""),
                        "username": str(m.get("username") or ""), "is_bot": bool(m.get("is_bot"))})
    return {"chat_id": str(chat["id"]), "group_title": str(chat.get("title") or ""),
            "members": members}


def parse_tap(update: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A tap on an inline button (a callback_query update), or None when this update is not one.
    Who tapped is Telegram's own record of the account (`from`), never anything in the data."""
    cq = update.get("callback_query") if isinstance(update, dict) else None
    if not isinstance(cq, dict) or not cq.get("id"):
        return None
    msg = cq.get("message") or {}
    chat = msg.get("chat") or {}
    frm = cq.get("from") or {}
    return {"id": str(cq["id"]), "from_id": str(frm.get("id") or ""), "is_bot": bool(frm.get("is_bot")),
            "chat_id": str(chat.get("id") or ""), "chat_type": str(chat.get("type") or ""),
            "message_id": str(msg.get("message_id") or ""), "text": str(msg.get("text") or ""),
            "data": str(cq.get("data") or ""),
            # The name Telegram gives the account that tapped (for a person with no record), and the chat's title.
            "name": _display(frm), "username": str(frm.get("username") or ""),
            "chat_title": str(chat.get("title") or "")}


async def send_video(chat_id: str, path: str, caption: str = "", buttons: Optional[list] = None) -> Optional[int]:
    """Send a local MP4 as playable video, never as a generic document. With `buttons` they go under it."""
    from pathlib import Path
    shadowed = {"chat_id": str(chat_id), "path": str(path), "caption": caption}
    if buttons:
        shadowed["reply_markup"] = {"inline_keyboard": buttons}
    if _intercept("sendVideo", shadowed) is not None:
        return None
    from .gate import replystyle
    content, entities = replystyle.entities(caption)
    form = {"chat_id": str(chat_id), "supports_streaming": "true", "caption": content,
            "caption_entities": json.dumps(entities)}
    if buttons:
        form["reply_markup"] = json.dumps({"inline_keyboard": fit_rows(buttons)})
    p = Path(path)
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(f"{API}/bot{token()}/sendVideo", data=form,
                                     files={"video": (p.name, p.read_bytes(), "video/mp4")})
        response.raise_for_status()
        body = response.json()
        if not body.get("ok"):
            raise RuntimeError("Telegram refused the proof video")
        return body.get("result", {}).get("message_id")

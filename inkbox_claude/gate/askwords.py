"""When Blatbot is missing something only the owner can give, the message IS the question.

The owner's rule (2026-12-10), after a message that explained what it could not do and that it had already
asked twice: never word it as "I can't do X"; ask him for the thing instead.

The rule (RULE, handed to every run with replystyle.RULE):

* What is missing from him (a fact, a choice, a file, a permission) is asked for in one short line, in the
  existing question format: the chat or subject in bold, then the question. Answer buttons when the options are
  knowable (the ask tool's options). Never "I can't ... without ...", "I'm unable to", "I don't have", "I won't",
  "I'll stop here", or an account of what was tried.
* Spoken to him as "you", never about him as "the owner" / "his".
* No blame and no bookkeeping: never that his answer "didn't resolve it", never "asked twice". An answer that
  did not settle it is asked again in fewer words or with choices; past the ask limit the question stays open as
  a card and nothing more is said.
* A real limit (a tool it lacks, a refusal) is a request for the one thing he can do ("Connect LinkedIn to let
  me read those"). With nothing he can do: one plain line of what happened.

Code holds the line at the one place every owner-bound run message passes (manager.send):
found() detects the wording; the run that wrote it is sent back to rewrite it (refusal(), from send_message and
the ask tool), and a message that gets through anyway (the run's closing text) is rewritten into the ask by
ensure(), a one-shot model turn that is held to the same detector. Nothing is ever stripped silently.
"""

from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME  # noqa: F401
from inkbox_claude.instance import ASSISTANT as _ASSISTANT, private as _private
from .outcomes import ASK_TOOL_NAME as _ASK_TOOL_NAME
import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# The example question the rules show: a chat's name in bold, then the question (private, per instance).
_EXAMPLE_ASK = str(_private("askwords", "example_ask", "<b>Weekly podcast.</b> Who is recording tomorrow?"))

RULE = (
    "WHEN YOU NEED SOMETHING FROM HIM. If you are missing something only he can give (a fact, a choice, a file, "
    "a permission), the message is the question: one short sentence asking for exactly that, with the chat or "
    f"subject in bold first, e.g. {_EXAMPLE_ASK} Use {_ASK_TOOL_NAME}, "
    "with options when the answers are knowable. Never write \"I can't ... without ...\", \"I'm unable to\", "
    "\"I don't have\", \"I won't\", \"I'll stop here\", or an account of what you tried. Speak to him as "
    f"\"you\", never about him as \"{_OWNER_FIRST}\" or \"his\". Never tell him his answer did not resolve it or that you "
    "asked before; if his answer did not settle it, ask again in fewer words or with choices. A real limit (a "
    "tool you lack, a refusal) is a request for the one thing he can do (\"Connect LinkedIn to let me read "
    "those\"); with nothing he can do, one plain line of what happened.\n"
    "HOW A QUESTION TO HIM READS. Word it the way a capable assistant would say it aloud: one complete, "
    "natural sentence (two only when it truly asks two things), with a verb, saying what is needed and what "
    "for, naming people and things by name. Short is good; clipped is not. Never a list of nouns with a "
    "question mark, a label, a command to him, or how to do something. When it asks for two things, ask for "
    "both plainly. Not \"Dana Lee's email and the time on the 19th, for the invite?\" but \"What is Dana "
    "Lee's email, and what time on the 19th should the invite be?\" Not \"Recipient?\" but \"Who should the "
    "budget summary go to?\" Not \"Paste the final text of the note to Omar.\" but \"What should the note to "
    "Omar say?\" A choice whose answers are its buttons can be short: \"Morning or afternoon?\" Say \"I\" for "
    "what you will do and \"you\" only for him (\"Who should I add?\", never \"Who should you add?\"), and "
    "leave out what you searched or could not find.\n"
)

# Detected wording, each with the short reason a run is told.
_APOS = r"['’]"
_PATTERNS = (
    ("inability", re.compile(
        rf"\bI(?:\s+(?:can{_APOS}?t|cannot|can\s+not)\b|(?:{_APOS}m|\s+am)\s+(?:not\s+able|unable)\b"
        rf"|\s+(?:won{_APOS}?t|will\s+not)\b|\s+(?:don{_APOS}?t|do\s+not)\s+have\b)", re.I)),
    ("stopping", re.compile(rf"\bI{_APOS}ll\s+stop\s+(?:here|now)\b|\bstopping\s+here\b|\bI\s+will\s+stop\b"
                            rf"|\bwithout\s+guessing\b|\brather\s+than\s+guess", re.I)),
    ("bookkeeping", re.compile(
        rf"\b(?:already\s+asked|asked\s+(?:you\s+)?(?:twice|two\s+times|\d+\s+times|again)\b"
        rf"|(?:your|his)\s+(?:answer|reply|response)\b[^.!?\n]{{0,40}}\b(?:didn{_APOS}t|did\s+not|doesn{_APOS}t|"
        rf"does\s+not|wasn{_APOS}t|was\s+not)\s+(?:resolve|answer|help|settle|work|clear|usable))", re.I)),
    ("third person", re.compile(rf"\b{re.escape(_OWNER_FIRST)}(?:{_APOS}s)?\b|\b(?:his|him)\s+(?:answer|reply|response|iMessages?|"
                                rf"messages|texts|inbox|calendar)\b|\bonly\s+he\b|\bonly\s+he\s+(?:has|knows)\b", re.I)),
)
_QUOTE_RE = re.compile(r"<\s*blockquote\s*>.*?<\s*/\s*blockquote\s*>", re.I | re.S)
_TAG_RE = re.compile(r"</?\s*(?:b|strong|i|em|blockquote)\s*>", re.I)

MAX_REFUSALS = 2        # a run is sent back this many times; after that the code rewrites it itself
_REFUSED: Dict[int, int] = {}


def found(text: str) -> List[str]:
    """The kinds of wording in a message to the owner that the rule forbids (empty when it is clean).
    Words inside a quoted blockquote are other people's and are not read."""
    body = _QUOTE_RE.sub(" ", str(text or ""))
    return [kind for kind, rx in _PATTERNS if rx.search(body)]


def refusal(kinds: List[str]) -> str:
    """What a run is told when its message to the owner is sent back."""
    return (
        "Not sent. This message says what you cannot do or talks about him in the third person ("
        + ", ".join(kinds) + f"). {_OWNER_FIRST} wants to be asked for the thing instead. If you are missing something "
        f"only he can give, call {_ASK_TOOL_NAME} with one short sentence asking for exactly that (give options when the "
        "answers are knowable) and stop. If it is a real limit, write the one thing he can do as a request "
        "(\"Connect LinkedIn to let me read those\"). If there is nothing he can do, one plain line of what "
        f"happened. Say \"you\", never \"{_OWNER_FIRST}\" or \"his\"; never say his answer did not resolve it or that you "
        "asked before; never \"I'll stop here\"."
    )


def sent_back(request_id: Optional[int]) -> bool:
    """True while this run may still be sent back to rewrite (counts the call)."""
    if request_id is None:
        return False
    n = _REFUSED.get(int(request_id), 0)
    if n >= MAX_REFUSALS:
        return False
    if len(_REFUSED) > 500:
        _REFUSED.clear()
    _REFUSED[int(request_id)] = n + 1
    return True


# -- a question to him is a sentence ------------------------------------------------------------
# The owner's rule (2026-12-12): a question is a complete sentence, never a list of fragments with a
# question mark ("<name>'s email and the time, for the invite?"). The question tool (the ask tool) refuses a question
# that is not a sentence once, with the reason (permhook); a second one from the same run goes through
# and is logged, so he is never kept from being asked at all.
#
# What counts, decided from every question runs had asked him up to 2026-12-12 (22 in the record; 18 read
# as sentences and pass here, 4 did not and are caught): cheap, conservative, word lists only.
#   * no verb and no question word: a list of nouns with a question mark, or a label ("Recipient?")
#   * a clipped echo: a verb straight into a question word ("Share what, with whom?")
#   * a command to him or how to do something: it opens with what he is to do ("Paste the final text
#     ...", "Sign into the school mail in a browser ...", "Tell me ...", "Send me ...")
#   * an account of what it tried ("I couldn't find ...", "I wasn't able to ..."), or the assistant naming
#     itself as the one who acts ("should <name> book ...") instead of saying "I"
# Let through: anything with a verb or opening with a question word, offers ("Start it now?", "Want me
# to draft it?"), and a short choice whose answers are its buttons ("Morning or afternoon?").
_QUESTION_WORDS = {"what", "what's", "whats", "which", "who", "who's", "whom", "whose", "when", "where",
                   "where's", "why", "how", "how's"}
_AUX = {"is", "are", "was", "were", "be", "been", "being", "am", "do", "does", "did", "have", "has", "had",
        "can", "could", "should", "would", "will", "shall", "may", "might", "must", "isn't", "aren't",
        "don't", "doesn't", "didn't", "can't", "won't", "wouldn't", "shouldn't", "haven't", "hasn't"}
# Verbs that are seldom the nouns a request is made of (never "email", "invite", "time", "call", "text").
_VERBS = {
    "want", "wants", "wanted", "need", "needs", "needed", "know", "knows", "knew", "mean", "means", "meant",
    "use", "used", "send", "sent", "make", "made", "go", "goes", "went", "get", "got", "give", "gave", "tell",
    "told", "share", "shared", "start", "started", "stop", "pick", "choose", "prefer", "sign", "signed",
    "paste", "keep", "add", "added", "remove", "delete", "move", "book", "booked", "schedule", "scheduled",
    "draft", "write", "wrote", "read", "find", "found", "look", "check", "see", "saw", "try", "let", "cancel",
    "approve", "include", "attach", "forward", "upload", "open", "click", "type", "connect", "log", "run",
    "post", "reach", "ask", "asked", "say", "said", "put", "come", "came", "take", "took", "leave", "left",
    "think", "like", "work", "works", "recording", "record", "speaking", "speak", "move",
    "happen", "happened", "belong", "belongs", "live", "lives", "stay", "wait", "change", "fix",
    "build", "built", "join", "meet", "pay", "paid", "buy", "bought", "reply", "replied", "answer",
    "confirm", "confirmed", "decide", "decided", "agree", "matter", "matters", "count", "counts",
}
_NOUN_VERBS = {"email", "text", "call", "invite", "message", "forward", "upload", "ping", "book", "schedule",
               "draft", "reply", "answer"}
_NOT_AFTER_A_VERB = {"and", "or", "for", "of", "address", "addresses", "list", "time", "from", "with", "on", "in"}
_PRONOUN_CONTRACTION_RE = re.compile(r"^(?:i|you|we|they|he|she|it|that|this|there|here|what|who|where|"
                                     r"how|let)'(?:s|re|ll|d|ve|m)$")
# What he is told to do (the first word of a command to him), and "tell me" / "send me" style asks.
# Words that also open an offer ("Email Dana the agenda?", "Forward it to Omar?") are left out, and so is
# "Connect ...": a system with no connection here is asked for that way (ownernamed, test_owner_named).
_COMMANDS = {"paste", "sign", "log", "type", "provide", "enter", "click", "describe", "grant", "enable",
             "install", "fill"}
_COMMAND_ME_RE = re.compile(r"^(?:please\s+)?(?:tell|send|give|show|text|email|forward|share)\s+me\b"
                            r"|^(?:please\s+)?let\s+me\s+know\b", re.I)
_ECHO_RE = re.compile(r"^[a-z]+\s+(?:what|which|who|whom|where|when)\b", re.I)
# What it tried, which the question has no room for ("I couldn't find a meeting yesterday, so ...").
_TRIED_RE = re.compile(r"\bI\s+(?:couldn['’]?t|could\s+not|wasn['’]?t\s+able|was\s+not\s+able|was\s+unable)\b",
                       re.I)
# The assistant speaking of itself by name as the one who acts ("Which restaurant should <name> book?").
_SELF_RE = re.compile(rf"\b(?:should|can|will|would|could|may|shall|do|does)\s+{re.escape(_ASSISTANT)}\b"
                      rf"|\b{re.escape(_ASSISTANT)}\s+(?:should|can|will|would|could|may|shall)\b", re.I)
_PAREN_RE = re.compile(r"\([^)]*\)")


def _words(text: str) -> List[str]:
    return re.findall(r"[a-z]+(?:'[a-z]+)?", text.lower().replace("’", "'"))


def not_a_sentence(question: str, options: Any = None) -> str:
    """Why a question to the owner is not a sentence he would want to read ("" when it is one)."""
    body = _TAG_RE.sub(" ", _QUOTE_RE.sub(" ", str(question or "")))
    # A bold subject the run put first ("<b>Book Club.</b> Who ...") is not part of the sentence.
    body = re.sub(r"^\s*[^.?!\n]{1,60}\.\s+(?=[A-Z])", "", body) if re.match(r"^\s*<b>", str(question or ""), re.I) \
        else body
    body = " ".join(_PAREN_RE.sub(" ", body).split())
    if not body:
        return ""
    words = _words(body)
    if not words:
        return ""
    first = words[0]
    choice = bool(options) and isinstance(options, list) and " or " in f" {body.lower()} "
    if choice and len(words) <= 12:
        return ""          # a short choice whose answers are its buttons ("Morning or afternoon?")
    if _COMMAND_ME_RE.match(body) or first in _COMMANDS:
        return ("it tells him what to do instead of asking him (\"" + " ".join(body.split()[:4]) + " ...\"). "
                "Ask for the thing itself as a question, e.g. \"What should the note to Omar say?\"")
    tried = _TRIED_RE.search(body)
    if tried:
        return ("it tells him what you tried (\"" + tried.group(0) + " ...\"). Ask only for the thing you need.")
    if _SELF_RE.search(body):
        return f"it calls you {_ASSISTANT}. Say \"I\" for what you will do and \"you\" only for him."
    if _ECHO_RE.match(body) and first not in _QUESTION_WORDS and first not in _AUX:
        return ("it is clipped (\"" + " ".join(body.split()[:3]) + " ...\"): a verb straight into a question "
                "word, with no one doing it. Ask the whole question, e.g. \"What should I share, and with whom?\"")
    if first in _QUESTION_WORDS or first in _AUX:
        return ""
    # An offer that opens with a word that is also a noun ("Email Dana the agenda now?", "Text the group?").
    offer = first in _NOUN_VERBS and len(words) > 1 and words[1] not in _NOT_AFTER_A_VERB
    has_verb = offer or any(w in _AUX or w in _VERBS or _PRONOUN_CONTRACTION_RE.match(w) for w in words)
    if has_verb:
        return ""
    return ("it has no verb: a list of nouns with a question mark reads like a note to yourself. Ask it as "
            "a sentence, e.g. \"What is Dana Lee's email, and what time on the 19th should the invite be?\"")


def sentence_refusal(reason: str) -> str:
    """What a run is told when its question to the owner is not a sentence."""
    return ("Not asked. Your question is not a sentence: " + reason + f" Call {_ASK_TOOL_NAME} again with the same "
            "question as one complete, natural sentence (two only when it asks two things), with a verb, saying "
            "what you need and what for, naming people and things. Never a command to him or how to do "
            "something.")


SENTENCE_RETRIES = 1    # a run is sent back this many times for a question that is not a sentence
_FRAGMENT_REFUSED: Dict[int, int] = {}


def sentence_sent_back(request_id: Optional[int]) -> bool:
    """True while this run may still be sent back to reword its question (counts the call). Past it the
    question goes through as written, and that is logged by the caller."""
    if request_id is None:
        return False
    n = _FRAGMENT_REFUSED.get(int(request_id), 0)
    if n >= SENTENCE_RETRIES:
        return False
    if len(_FRAGMENT_REFUSED) > 500:
        _FRAGMENT_REFUSED.clear()
    _FRAGMENT_REFUSED[int(request_id)] = n + 1
    return True


# A yes-or-no question on his own request that asks whether to do the work: his message already answered it
# (2026-12-15: "for the buyers tab please add filters ..." was met with "Shall I make the finer Buyers tab
# filters ...?" and nothing was made). A step that goes out to others or cannot be undone is still asked.
_DO_IT_RE = re.compile(r"^(?:shall|should|can|may)\s+i\b|^(?:do|would)\s+you\s+(?:want|like)\s+me\s+to\b"
                       r"|^want\s+me\s+to\b|^(?:is\s+it\s+)?(?:ok|okay|alright|fine)\s+(?:if\s+i|to|for\s+me\s+to)\b"
                       r"|^(?:go\s+ahead|proceed)\b", re.I)
_OUTWARD_RE = re.compile(r"\b(?:send|sent|email|text|message|reply|forward|post|publish|tweet|merge|deploy|release|"
                         r"delete|remove|drop|erase|wipe|cancel|archive|revoke|pay|charge|buy|purchase|refund|"
                         r"transfer|wire|book|invite|submit|share|sign|overwrite|reset|unsubscribe|close)"
                         r"(?:s|es|ed|d|ing)?\b", re.I)
# His message itself asks to be checked with first ("ask me before you start", "wait for my ok"): then a
# yes-or-no question before the work is what he asked for, and it goes.
_CHECK_FIRST_RE = re.compile(r"\b(?:ask|check\s+with|confirm\s+with|run\s+(?:it|this|that)\s+by|clear\s+(?:it|this|that)"
                             r"\s+with)\s+me\b|\bpermission\b|\bbefore\s+you\s+(?:start|do|make|build|go|change|begin)\b"
                             r"|\bwait\s+for\s+my\b|\bmy\s+(?:ok|okay|approval|go[\s-]ahead|sign[\s-]?off|yes)\b", re.I)
OWN_WORK_RETRIES = 1    # a run is sent back this many times for asking whether to do what he asked
_OWN_WORK_REFUSED: Dict[int, int] = {}


def _question_body(question: str) -> str:
    """The question's own sentence: no quoted words, tags or bold subject in front."""
    body = _TAG_RE.sub(" ", _QUOTE_RE.sub(" ", str(question or "")))
    if re.match(r"^\s*<b>", str(question or ""), re.I):
        body = re.sub(r"^\s*[^.?!\n]{1,60}\.\s+(?=[A-Z])", "", body)
    return " ".join(body.split())


def asks_whether_to_do_it(question: str, kind: Any) -> bool:
    """A yes-or-no question asking whether to go ahead with work ("Shall I make ...?", "Want me to start?")
    that names no step going out to others or that cannot be undone (a send, a merge, a delete, a payment)."""
    if kind != "permission":
        return False
    body = _question_body(question)
    return bool(_DO_IT_RE.match(body)) and not _OUTWARD_RE.search(body)


def asked_to_check_first(message: str) -> bool:
    """His message asks to be checked with before the work ("ask me before you start")."""
    return bool(_CHECK_FIRST_RE.search(str(message or "")))


def own_work_sent_back(request_id: Optional[int]) -> bool:
    """True while this run may still be sent back for asking whether to do what he asked (counts the call).
    Past it the question goes through as written: a run that truly needs his yes still reaches him."""
    if request_id is None:
        return False
    n = _OWN_WORK_REFUSED.get(int(request_id), 0)
    if n >= OWN_WORK_RETRIES:
        return False
    if len(_OWN_WORK_REFUSED) > 500:
        _OWN_WORK_REFUSED.clear()
    _OWN_WORK_REFUSED[int(request_id)] = n + 1
    return True


def own_work_refusal() -> str:
    """What a run is told when it asks him whether to do the work his own message asks for."""
    return (f"Not asked. {_OWNER_FIRST}'s message already asks for this work, so it is his yes: do it now. For "
            "code, call change_code; it opens a PR and only the merge waits for his yes. Ask only if something "
            "is truly undecided (which of two things he means: kind \"input\", with the choices as options), or "
            "if a tool's answer in this run said this step needs his yes; then ask again.")


_SUBJECT_RES = (
    re.compile(r"\bReply to (.{1,40}?) on iMessage\b", re.I),
    re.compile(r"\bdraft(?:ing)? a reply (?:from my \w+ )?to (.{1,60}?)(?: \(chat\b|[.,]|$)", re.I),
)


def subject_of(context: str) -> str:
    """The chat or person a request was about, when its words name one ("" when not)."""
    for rx in _SUBJECT_RES:
        m = rx.search(str(context or ""))
        if m:
            return m.group(1).strip()
    return ""


REWRITE_SYSTEM = (
    f"You rewrite one message that Blatbot (an assistant) was about to send to its owner, {_OWNER_FIRST}. Speak to him as "
    "\"you\". The draft says what the assistant cannot do or talks about him in the third person. Rewrite it by "
    "this rule only:\n"
    "- If something is missing that only he can give (a fact, a choice, a file, a permission), the message is "
    "one short question asking for exactly that. Start with the chat or subject in bold, <b>Name.</b>, when the "
    f"context names one, then the question, e.g. {_EXAMPLE_ASK}\n"
    "- If it is a limit he can fix, one short request for the one thing he can do (e.g. Connect LinkedIn to let "
    "me read those).\n"
    "- If there is nothing he can do, one plain line of what happened, with no apology and no blame.\n"
    "Never use: I can't, I cannot, I'm unable, I'm not able, I won't, I don't have, I'll stop here, rather than "
    "guess; never mention that you asked before, that his answer did not help, or what you tried; never write "
    f"the name {_OWNER_FIRST} or his/him. Keep names, dates and facts exactly as in the draft; invent nothing. One line, "
    "at most 140 characters, the only tag allowed is <b>. Reply with the message text only."
)


async def _model(system: str, prompt: str) -> str:
    from .prepare import ask_model
    return await ask_model(system, prompt)


async def rewrite(text: str, context: str = "", *, model: Any = None) -> str:
    """The message rewritten into the ask, held to found(); the original text if no clean rewrite
    comes back (the failure is logged, never hidden)."""
    ask = model or _model
    subject = subject_of(context)
    prompt = ("Draft to rewrite:\n" + str(text or "").strip()
              + ("\n\nWhat he had asked for (context):\n" + " ".join(str(context).split())[:600] if context else "")
              + ("\n\nThe chat or subject it is about: " + subject if subject else ""))
    last = ""
    for attempt in range(2):
        try:
            out = " ".join(str(await ask(REWRITE_SYSTEM, prompt + (
                "" if not last else "\n\nYour last try still broke the rule: " + last)) or "").split())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[askwords] rewrite failed (%s); the message goes as written", type(exc).__name__)
            return text
        out = out.strip().strip('"')
        if out and not found(out):
            return out
        last = out
    logger.warning("[askwords] no clean rewrite after two tries; the message goes as written")
    return text


async def ensure(text: str, context: str = "", *, model: Any = None) -> str:
    """A message to the owner as it may go out: unchanged when clean, else rewritten into the ask."""
    kinds = found(text)
    if not kinds:
        return text
    logger.info("[askwords] rewriting a message to the owner (%s)", ", ".join(kinds))
    return await rewrite(text, context, model=model)

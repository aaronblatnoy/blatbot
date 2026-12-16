"""Any setting the console can change, changed from the owner's own chat: one card, and nothing
changes until he taps.

The owner's rule (2026-12-12): every setting the console can change can also be changed by chat, as a
readable card with a button that confirms it.

What can be changed is read from the registry, never kept by hand here: every knob in
``settings.KNOBS`` (the NOTIFY_* switches are knobs too), and each watched source's on/off (the
console's Proactive page, ``console/prepared.set_feed``). A knob added to the registry later is
changeable by chat with no new code: its label is its name and its values are shown as they are,
until ``settings.PLAIN`` gives it plainer words.

His words become one setting and one value in two ways:

* ``match``: code alone, for the common phrasings ("turn suggestions on", "pause schedules", "set the
  group bar to 0.6", "use the stronger model for quick replies", "is suggestions on?"). The part that
  names the setting must resolve to a real one in the registry, and the value must be one it takes.
* ``translate``: for anything else that looks like a setting ("reply in groups only when asked"), the
  fast model is given the message and the catalogue (each setting's id, plain name, kind, current
  value and the values it takes) and answers with ids and values in JSON. It decides nothing: code
  then keeps only ids that are in the registry, reads each value with the same parser the code path
  uses, and builds the same card.

The card (``render``): the setting's plain name in bold, a blank line, then ``current → new`` in the
words the console uses, with one button named for the change (Turn on, Switch to Opus, Set to 0.6,
Pause) and Not now. Several settings his words could mean: one button per setting, by name, each
leading to its card. A value already set: says so, no button. A value the setting does not take: the
values it does take, as buttons. A question: the name and its value, with a button to change it when it
is a switch or a small choice.

A tap (``tap``, Telegram ``set:<token>:<action>``) is accepted from the owner only, in his private chat,
on a card that is still open, once: it applies the change through the very function the console's
endpoint calls (``console/api.settings_set``; the Schedules page's ``schedules_global``; the Proactive
page's ``set_feed``), then the card is edited in place to the new state in a few words and loses its
buttons. Typing a button's label right after the card ("Turn on", "Not now") is the same tap, which is
how the card works on iMessage, where there are no buttons.

A role bound to a group chat (gate/chatroles.py, the Roles page's chat chips) is a switch too: "anyone in <chat> is
<role>", "bind the <role> role to <chat>" (admincmd.match) open the card for that role and chat, with Bind / Unbind.
The tap changes it through the console's own bind_role_chat / unbind_role_chat, audited like the console's change.

Never by chat: a key, a token, a password or an OAuth client (``secret_name``). The card says it is
changed in the console and never repeats what he typed.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets as _secrets
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from . import cardcontract
from . import settings as gate_settings

logger = logging.getLogger(__name__)

PREFIX = "set:"
STATE_KEY = "SETTING_CARD:"
TTL = 24 * 3600
NOT_NOW = "Not now"
_DATA_RE = re.compile(r"^set:([0-9a-f]{8}):(go|no|o\d{1,2})$")
_MAX_OPTIONS = 5

# Words in his phrase that say nothing about which setting he means.
_FILLER = {"the", "my", "your", "our", "a", "an", "all", "every", "of", "for", "to", "in", "on", "off", "at",
           "it", "its", "me", "you", "i", "please", "now", "setting", "settings", "switch", "option", "this",
           "that", "and", "with", "from", "is", "are", "be", "set", "turn", "turned", "use", "used", "so",
           "just", "currently", "right", "also"}
_ON = {"on", "true", "yes", "1", "enable", "enabled", "start", "started", "resume", "resumed", "unpause", "active"}
_OFF = {"off", "false", "no", "0", "disable", "disabled", "stop", "stopped", "pause", "paused", "inactive", "none"}
_UP = re.compile(r"\b(?:stronger|strongest|better|best|smarter|smartest|bigger|biggest|more capable|most capable|top|"
                 r"heavier|higher)\b", re.I)
_DOWN = re.compile(r"\b(?:weaker|weakest|faster|fastest|cheaper|cheapest|smaller|smallest|lighter|lightest|"
                   r"quicker|quickest|lower)\b", re.I)
_EXTREME = re.compile(r"\b(?:strongest|best|smartest|biggest|most capable|top|weakest|fastest|cheapest|smallest|"
                      r"lightest|quickest)\b", re.I)


def _norm(text: Any) -> str:
    return " ".join(str(text or "").replace("’", "'").replace("-", " ").split()).strip().lower()


def _words(text: Any) -> List[str]:
    return [w for w in re.findall(r"[a-z0-9']+", _norm(text)) if w not in _FILLER and len(w) >= 2]


def _same_word(w: str, h: str) -> bool:
    """His word names this registry word: the same word, a plural, or a form of it ("texting" for "text")."""
    if w == h or w.rstrip("s") == h.rstrip("s"):
        return True
    return (h.startswith(w) and len(w) >= 4) or (w.startswith(h) and len(h) >= 4)


# ---------------------------------------------------------------------------------------------------
# the registry, as switches
# ---------------------------------------------------------------------------------------------------

@dataclass
class Switch:
    """One thing the console can change, as chat shows it."""
    key: str                     # the registry name (never shown to him)
    name: str                    # its plain name
    kind: str                    # bool, choice, number, text
    knob: Dict[str, Any] = field(default_factory=dict)
    feed: str = ""               # a watched source's on/off, not a knob
    binding: Dict[str, str] = field(default_factory=dict)   # {"role", "chat", "title"}: a role bound to a chat
    store: Any = None            # the store a binding is read from and written to

    # -- values ------------------------------------------------------------------------------------
    @property
    def choices(self) -> List[str]:
        return [str(c) for c in self.knob.get("choices") or []]

    @property
    def restart(self) -> bool:
        return bool(self.knob.get("restart"))

    def current(self) -> Any:
        if self.binding:
            try:
                return any(b["chat"] == self.binding["chat"]
                           for b in self.store.role_chat_bindings().get(self.binding["role"], []))
            except Exception:  # noqa: BLE001 - unknown reads as not bound
                return False
        if self.feed:
            from . import feeds
            return self.feed not in feeds.disabled()
        return gate_settings.get(self.key)

    def word(self, value: Any) -> str:
        """A value the way the console says it: On / Off, Opus, iMessage, 0.45, the text."""
        words = self.knob.get("words") or {}
        if self.kind == "bool":
            on = bool(value) if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")
            return str(words.get("on" if on else "off") or ("On" if on else "Off"))
        if self.kind == "choice":
            v = str(value)
            if v in words:
                return str(words[v])
            from . import wording
            return wording._CHOICE_WORDS.get(v) or (v[:1].upper() + v[1:])
        if self.kind == "number":
            from . import wording
            return wording.setting_value_text(value, "number")
        text = " ".join(str(value if value is not None else "").split())
        return text or "Blank"

    def verb(self, value: Any) -> str:
        """The button that makes this the value."""
        if self.kind == "bool":
            on = bool(value)
            verbs = self.knob.get("verbs") or {}
            return str(verbs.get("on" if on else "off") or ("Turn on" if on else "Turn off"))
        if self.kind == "choice":
            return f"Switch to {self.word(value)}"
        if self.kind == "number":
            return f"Set to {self.word(value)}"
        return "Set"

    def same(self, a: Any, b: Any) -> bool:
        if self.kind == "bool":
            return bool(a) == bool(b)
        if self.kind == "number":
            try:
                return float(a) == float(b)
            except (TypeError, ValueError):
                return False
        return " ".join(str(a if a is not None else "").split()) == " ".join(str(b if b is not None else "").split())

    def valid(self, value: Any) -> bool:
        if self.feed or self.binding:
            return isinstance(value, bool)
        try:
            gate_settings.coerce(self.key, value)
            return True
        except (ValueError, TypeError):
            return False

    def parse(self, raw: Any) -> Tuple[bool, Any]:
        """(whether this setting takes it, the value) for the value in his words. A number out of range
        comes back (False, the number), so the card can say what the setting takes."""
        w = _norm(raw).strip(" .!?\"'")
        if self.kind == "bool":
            on_words = {_norm(x) for x in self.knob.get("on_words") or []}
            off_words = {_norm(x) for x in self.knob.get("off_words") or []}
            named = self.knob.get("words") or {}
            if w in on_words or w == _norm(named.get("on")):
                return True, True
            if w in off_words or w == _norm(named.get("off")):
                return True, False
            if w in _ON:
                return True, True
            if w in _OFF:
                return True, False
            return False, None
        if self.kind == "choice":
            bare = re.sub(r"^(?:the|a|an)\s+", "", w)
            bare = re.sub(r"\s+(?:model|one|mode|option)$", "", bare)
            for c in self.choices:
                if bare in (c.lower(), _norm(self.word(c)), _norm(self.word(c)).replace(" ", "")) or \
                        bare.replace(" ", "") == c.lower():
                    return True, c
            ranks = [str(r) for r in self.knob.get("ranks") or [] if str(r) in self.choices]
            cur = str(self.current())
            if ranks and cur in ranks and (_UP.search(w) or _DOWN.search(w)):
                i = ranks.index(cur)
                if _UP.search(w):
                    j = len(ranks) - 1 if _EXTREME.search(w) else min(len(ranks) - 1, i + 1)
                else:
                    j = 0 if _EXTREME.search(w) else max(0, i - 1)
                return True, ranks[j]
            return False, None
        if self.kind == "number":
            m = re.fullmatch(r"([-+]?\d+(?:\.\d+)?|[-+]?\.\d+)\s*(%|percent)?(?:\s+[a-z]+)?", w)
            if not m:
                return False, None
            f = float(m.group(1))
            if m.group(2) and (self.knob.get("max") is not None and float(self.knob["max"]) <= 1):
                f = f / 100.0
            value: Any = int(f) if f.is_integer() and float(self.knob.get("default") or 0).is_integer() else f
            return self.valid(value), value
        text = " ".join(str(raw or "").split()).strip("\"'“”")
        return bool(text), text

    def offered(self, *, asking: bool = False) -> List[Any]:
        """The values a card offers as buttons: the other side of a switch, the other choices, a number's
        ends. A question offers buttons for a switch or a small choice only."""
        cur = self.current()
        if self.kind == "bool":
            return [not bool(cur)]
        if self.kind == "choice":
            others = [c for c in self.choices if c != str(cur)]
            return others if (not asking or len(self.choices) <= 4) else []
        if self.kind == "number" and not asking:
            ends = []
            for end in ("min", "max"):
                if self.knob.get(end) is not None:
                    v = self.knob[end]
                    v = int(v) if float(v).is_integer() and float(self.knob.get("default") or 0).is_integer() else v
                    if not self.same(v, cur) and all(not self.same(v, e) for e in ends):
                        ends.append(v)
            return ends
        return []

    # -- names -------------------------------------------------------------------------------------
    def phrases(self) -> List[str]:
        """Every whole name his words may use for it."""
        out = [self.name, self.knob.get("label") or ""] + list(self.knob.get("aliases") or [])
        return [p for p in (_norm(x) for x in out) if p]

    def hay(self) -> set:
        found = set()
        for p in self.phrases():
            found.update(_words(p))
        if not self.feed and not self.binding:
            found.update(w for w in self.key.lower().split("_") if len(w) >= 3 and w not in ("gate", "min", "max"))
        return found


def _knob_name(knob: Dict[str, Any]) -> str:
    name = knob.get("short") or knob.get("label")
    if name:
        return " ".join(str(name).split())
    return str(knob["name"]).replace("_", " ").lower().capitalize()


def switches() -> List[Switch]:
    """Everything chat can change, read from the registry now."""
    out = [Switch(k["name"], _knob_name(k), str(k.get("kind") or "text"), k)
           for k in gate_settings.KNOBS if not k.get("secret")]
    try:
        from . import feeds, feedspecs
        titles = {name: title for name, title, *_ in feedspecs.catalog()}
        for src in feeds.SOURCES:
            title = titles.get(src) or src.replace("_", " ").capitalize()
            knob = {"name": f"feed:{src}", "kind": "bool", "label": f"{title} feed",
                    "aliases": [f"{src.replace('_', ' ')} feed", f"the {title.lower()} feed"]}
            out.append(Switch(f"feed:{src}", f"{title} feed", "bool", knob, feed=src))
    except Exception as exc:  # noqa: BLE001 - the knobs still work without the feed list
        logger.debug("[settingcard] no feed switches: %s", exc)
    return out


BIND_PREFIX = "bind:"


def binding_switch(store: Any, role: str, chat: Any, title: str = "") -> Optional[Switch]:
    """The switch for one role bound to one Telegram group chat (gate/chatroles.py). None for the locked role, an
    unknown role or a chat that is not a Telegram group."""
    from . import chatroles
    role = " ".join(str(role or "").split()).lower()
    c = chatroles.norm_chat(chat)
    if store is None or not c or not role or role == store.COMMANDER_ROLE:
        return None
    if not any(r["name"] == role for r in store.roles()):
        return None
    title = " ".join(str(title or "").split()) or store.bound_chats().get(c) or next(
        (g.get("title") or "" for g in store.known_group_chats() if chatroles.norm_chat(g.get("chat_id")) == c), "")
    key = f"{BIND_PREFIX}{c}|{role}"
    name = f"{role[:1].upper() + role[1:]} for everyone in {title or 'the chat'}"
    knob = {"name": key, "kind": "bool", "label": name, "words": {"on": "Bound", "off": "Not bound"},
            "verbs": {"on": "Bind", "off": "Unbind"}}
    return Switch(key, name, "bool", knob, binding={"role": role, "chat": c, "title": title}, store=store)


def for_binding(store: Any, role: str, chat: Any, title: str = "", *, on: bool = True) -> Optional[Ask]:
    """The card that binds (or unbinds) a role to a group chat; nothing changes until he taps."""
    sw = binding_switch(store, role, chat, title)
    return Ask("change", [(sw, "on" if on else "off")]) if sw is not None else None


def switch(key: str, store: Any = None) -> Optional[Switch]:
    if key.startswith(BIND_PREFIX):
        chat, _, role = key[len(BIND_PREFIX):].partition("|")
        return binding_switch(store, role, chat)
    return next((s for s in switches() if s.key == key), None)


def find(text: str) -> Tuple[str, List[Switch]]:
    """The settings his words name, and how well: "exact" (a whole name or alias), "strong" (two or
    more distinctive words, all in one setting's names), "weak" (one word), or "" (none)."""
    want = re.sub(r"^(?:the|my|your|our|all|every)\s+", "", _norm(text))
    want = re.sub(r"\s+(?:setting|settings|switch|option)$", "", want)
    if not want:
        return "", []
    every = switches()
    exact = [s for s in every if want in s.phrases()]
    if exact:
        return "exact", exact
    words = _words(want)
    if not words:
        return "", []
    hits = [s for s in every if all(any(_same_word(w, h) for h in s.hay()) for w in words)]
    if len(hits) > 1:
        # One setting with a single name that holds every word he used beats ones that need two names
        # ("goal notices" is Text me goal notices, not Suggestions plus its alias).
        def cover(s: Switch) -> int:
            return max((sum(any(_same_word(w, h) for h in _words(p)) for w in words) for p in s.phrases()), default=0)
        best = max(cover(s) for s in hits)
        top = [s for s in hits if cover(s) == best]
        if best == len(words) and len(top) == 1:
            hits = top
    return ("strong" if len(words) >= 2 else "weak"), hits


# ---------------------------------------------------------------------------------------------------
# secrets: never by chat
# ---------------------------------------------------------------------------------------------------

_SECRET_WORDS = re.compile(
    r"\b(?:tokens?|api ?keys?|(?:access|secret|private|ssh|signing|license|bot) keys?|passwords?|passcodes?|"
    r"passphrases?|secrets?|credentials?|oauth(?: clients?)?|client (?:ids?|secrets?)|bearer)\b", re.I)


def _secret_names() -> List[Tuple[str, str]]:
    """(words that name it, its plain name) for every secret the console holds: a bot's own keys
    (contacts.SECRETS, agents' keys), a connection's key (its registry's secret label)."""
    out: List[Tuple[str, str]] = []
    try:
        from .. import contacts
        out += [(title.lower(), title) for title in contacts.SECRETS.values()]
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import connections
        for key, entry in (getattr(connections, "CATALOG", None) or {}).items():
            if isinstance(entry, dict) and entry.get("auth") in ("secret", "oauth"):
                label = entry.get("secret_label") or ("sign-in" if entry.get("auth") == "oauth" else "key")
                title = str(entry.get("title") or key)
                label = label if label[:2].isupper() else label[:1].lower() + label[1:]
                out.append((title.lower(), f"{title} {label}"))
    except Exception:  # noqa: BLE001
        pass
    return out


def secret_name(target: str, value: str = "") -> Optional[str]:
    """The plain name of the secret his words are about, or None when they are not about one: the part
    that names the setting says token, key, password, OAuth client or the name of a key the console
    holds, or the value is credential-shaped (logredact's patterns). The value he typed is never part
    of the name."""
    from .. import logredact
    t = _norm(target)
    known = [(words, name) for words, name in _secret_names() if words and words in t]
    named_key = bool(known) and bool(re.search(r"\b(?:keys?|tokens?|sign ?in|login)\b", t))
    if not (_SECRET_WORDS.search(t) or named_key or logredact.has_credential(target)
            or logredact.has_credential(value)):
        return None
    for words, name in known:
        if words in t:
            return name
    return "Keys and tokens"


# ---------------------------------------------------------------------------------------------------
# what he asked: code first
# ---------------------------------------------------------------------------------------------------

@dataclass
class Ask:
    intent: str                                  # "change", "ask" or "secret"
    options: List[Tuple[Switch, str]] = field(default_factory=list)    # (setting, value in his words)
    secret: str = ""
    source: str = "words"                        # "words" (code) or "model"
    head: str = ""                               # other replies the same message got, kept above the card
    intents: List[str] = field(default_factory=list)                   # per option, when they differ


def merge(asks: List[Ask]) -> Ask:
    """Several settings asks from one message as one card: a secret wins; one ask is itself; more become
    one "which one" card over all of them."""
    asks = [a for a in asks if a is not None]
    secret = next((a for a in asks if a.intent == "secret"), None)
    if secret is not None or len(asks) == 1:
        return secret or asks[0]
    options, intents = [], []
    for a in asks:
        for opt in a.options:
            if all(opt[0].key != o[0].key for o in options):
                options.append(opt)
                intents.append(a.intent)
    kinds = set(intents)
    return Ask(kinds.pop() if len(kinds) == 1 else "change", options[:_MAX_OPTIONS], intents=intents[:_MAX_OPTIONS])


_A = r"(?:(?:the|my|your|our|all|every)\s+)?"
_V_ONOFF = r"(?P<v>on|off)"
_PATTERNS: List[Tuple[str, str, re.Pattern]] = [(kind, need, re.compile(p, re.I)) for kind, need, p in [
    # (intent, how strongly the setting must be named, pattern). "verb": an on/off verb said what to do,
    # so one distinctive word is enough when the value fits; "strong": two words or a whole name.
    ("ask", "strong", r"^(?:is|are) " + _A + r"(?P<x>.+?) (?:turned |switched |set )?"
                      r"(?:on|off|enabled|disabled|paused|running|active)$"),
    ("ask", "strong", r"^what(?:'s| is| are) " + _A + r"(?P<x>.+?) set to(?: now)?$"),
    ("ask", "strong", r"^(?:what|which) (?P<x>.+?) (?:do|does) " + _A + r"(?P<y>.+?) use(?: now)?$"),
    ("ask", "two", r"^what(?:'s| is| are) " + _A + r"(?P<x>.+?)(?: (?:at|now|currently|right now))?$"),
    ("change", "verb", r"^(?:turn|switch|set) " + _V_ONOFF + r" " + _A + r"(?P<x>.+)$"),
    ("change", "verb", r"^(?:turn|switch|set|put) " + _A + r"(?P<x>.+?) " + _V_ONOFF + r"$"),
    ("change", "strong", r"^(?:set|change|put|switch|update) " + _A + r"(?P<x>.+?) (?:to|at) (?P<v>.+)$"),
    ("change", "strong", r"^use (?P<v>.+?) for " + _A + r"(?P<x>.+)$"),
    ("change", "verb", r"^(?P<v>enable|disable|pause|unpause|resume|stop|start) " + _A + r"(?P<x>.+)$"),
    ("change", "strong", r"^" + _A + r"(?P<x>.+?) " + _V_ONOFF + r"$"),
]]


def _clean(text: str) -> str:
    from . import accesscmd
    return accesscmd.clean(text).rstrip("?").strip()


def match(text: str, store: Any = None) -> Optional[Ask]:
    """His message as a settings change or question, by code alone, or None. Claimed only when the part
    that names a setting resolves to real ones in the registry."""
    t = _clean(text)
    if not t or len(t) > 200:
        return None
    for intent, need, pattern in _PATTERNS:
        m = pattern.match(t)
        if not m:
            continue
        g = m.groupdict()
        target = " ".join(x for x in (g.get("x"), g.get("y")) if x)
        value = (g.get("v") or "").strip()
        secret = secret_name(target, value)
        if secret:
            return Ask("secret", secret=secret)
        quality, hits = find(target)
        if g.get("y") and not hits:
            quality, hits = find(f"{g['y']} {g['x']}")
        if not hits or len(hits) > _MAX_OPTIONS:
            continue
        if need == "strong" and quality == "weak":
            continue
        if need == "two" and len(_words(target)) < 2:
            continue        # "what are my schedules" is a list, not the Schedules switch
        if intent == "ask":
            return Ask("ask", [(s, "") for s in hits])
        fits = [s for s in hits if s.parse(value)[0]]
        if quality == "weak" and not fits:
            continue        # one loose word and a value no setting it names takes: ordinary talk
        chosen = fits or hits
        return Ask("change", [(s, value) for s in chosen])
    return None


def for_key(key: str, value: str = "", *, intent: str = "change") -> Optional[Ask]:
    sw = switch(key)
    return Ask(intent, [(sw, value)]) if sw is not None else None


def from_access(cmd: Dict[str, Any]) -> Optional[Ask]:
    """An access command's set_setting / show_setting (accesscmd.match) as a card, resolved the same
    way accesscmd resolves it."""
    from . import accesscmd
    words = str(cmd.get("setting") or "")
    secret = secret_name(words, str(cmd.get("value") or ""))
    if secret:
        return Ask("secret", secret=secret)
    key = words if gate_settings.known(words) else None
    if key is None:
        row = accesscmd.resolve_setting(words)
        key = row["name"] if row else None
    if key is None:
        _q, hits = find(words)
        if not hits or len(hits) > _MAX_OPTIONS:
            return None
        if cmd.get("action") == "show_setting":
            return Ask("ask", [(s, "") for s in hits])
        return Ask("change", [(s, str(cmd.get("value") or "")) for s in hits])
    if cmd.get("action") == "show_setting":
        return for_key(key, intent="ask")
    return for_key(key, str(cmd.get("value") if cmd.get("value") is not None else ""))


def feed_command(text: str) -> Optional[Ask]:
    """The old "feed <name> on|off" command, as the same card."""
    m = re.fullmatch(r"feed\s+(\w+)\s+(on|off)", str(text or "").strip().lower())
    if not m:
        return None
    return for_key(f"feed:{m.group(1)}", m.group(2))


# ---------------------------------------------------------------------------------------------------
# what he asked: the model, checked by code
# ---------------------------------------------------------------------------------------------------

_MODEL_CUES = re.compile(
    r"\b(?:turn(?:ed)? (?:on|off)|switch(?:ed)? (?:on|off|to)|enable|disable|pause|resume|unpause|set (?:the|my|your|it)|"
    r"change (?:the|my|your)|use (?:the|a|an)|stronger|weaker|smarter|cheaper|higher|lower|raise|increase|decrease|"
    r"only when|only if|unless|stop (?:texting|sending|telling|showing)|don'?t (?:text|send|tell|show|save|copy|ping)|"
    r"(?:is|are) .{1,40} (?:on|off)|set to|what .{1,40} use|how (?:often|long|many)|"
    # a standing preference, said loosely: "stop pinging me about goals", "ask me before every message",
    # "no more suggestions", "be quieter at night", "dream at 4am instead", "let schedules run again"
    r"from now on|instead|any ?more|no more|never|always|only|every|whenever|quieter|louder|less often|"
    r"more often|ping(?:ing)? me|copy me|text me|tell me (?:when|about)|notify me|ask me before|"
    r"(?:don'?t|do not|stop) \w+ing|let .{1,30} run|wait \d|make (?:the|my)|dream)\b", re.I)

SYSTEM = """You read one message from the owner of an assistant and decide whether he is changing, or asking
about, one of the assistant's settings in the catalogue. Return only JSON:
{"intent": "change" | "ask" | "none", "matches": [{"id": "<catalogue id>", "value": "<new value>"}]}
- "change": he wants a setting changed. "value" is the new value in the catalogue's own words for that
  setting: one of its values for a choice, on or off for a switch, a number for a number, the text for a
  text. For "stronger", "higher", "a bit lower" and the like, work it out from the setting's current value.
- "ask": he wants to know what a setting is set to. Leave "value" empty.
- More than one match only when his words could fairly mean more than one setting; at most four.
- "none" when the message is about anything else: a task, a question about the world, a message for
  someone. When unsure, "none".
- Only ids from the catalogue. Ids are for you; never invent one.
Keys, tokens, passwords and other secrets are not in the catalogue and are never a match."""


def relevant(text: str) -> bool:
    """Worth asking the model: short, worded like a settings change or question, and using a word the
    registry uses. Never a message with a credential in it."""
    from .. import logredact
    t = _clean(text)
    if not t or len(t.split()) > 20 or logredact.has_credential(t) or not _MODEL_CUES.search(t):
        return False
    said = set(_words(t))
    generic = {"send", "sends", "message", "messages", "email", "emails", "text", "texts", "people", "work",
               "time", "times", "asks", "what", "when", "only"}
    for sw in switches():
        for h in sw.hay():
            if len(h) >= 4 and h not in generic and any(_same_word(w, h) for w in said if len(w) >= 4):
                return True
    return False


def catalogue() -> List[Dict[str, Any]]:
    out = []
    for sw in switches():
        row: Dict[str, Any] = {"id": sw.key, "name": sw.name, "kind": sw.kind, "now": sw.word(sw.current())}
        if sw.kind == "bool":
            row["values"] = [sw.word(True), sw.word(False)]
        elif sw.kind == "choice":
            row["values"] = [sw.word(c) for c in sw.choices]
        elif sw.kind == "number":
            row["range"] = [sw.knob.get("min"), sw.knob.get("max")]
        about = " ".join(str(sw.knob.get("help") or "").split())
        if about:
            row["about"] = re.split(r"(?<=[.!?])\s", about, 1)[0][:160]
        if sw.knob.get("label") and _norm(sw.knob["label"]) != _norm(sw.name):
            row["also_called"] = sw.knob["label"]
        out.append(row)
    return out


async def translate(message: str, *, model_call: Optional[Callable[..., Awaitable[str]]]) -> Optional[Ask]:
    """The fast model's reading of a message the code path did not claim, checked by code. None when it
    is not about a setting, or the model is unavailable (the usual flow goes on)."""
    from .. import logredact
    if model_call is None or logredact.has_credential(message):
        return None
    try:
        facts = {"message": _clean(message), "catalogue": catalogue()}
        raw = await asyncio.wait_for(model_call(
            [{"role": "system", "content": SYSTEM},
             {"role": "user", "content": json.dumps(facts, ensure_ascii=False, default=str)}],
            json_mode=False), timeout=8.0)
        data = json.loads(str(raw or "").strip().removeprefix("```json").removesuffix("```").strip())
    except Exception:  # noqa: BLE001 - provider, timeout or bad JSON: the usual flow continues
        logger.debug("[settingcard] model reading unavailable", exc_info=True)
        return None
    return checked(data)


def checked(data: Any) -> Optional[Ask]:
    """The model's answer, kept only where the registry agrees: known ids, values the setting takes (a
    single setting may keep a value it does not take, so the card can offer what it does)."""
    if not isinstance(data, dict) or data.get("intent") not in ("change", "ask"):
        return None
    intent = data["intent"]
    options: List[Tuple[Switch, str]] = []
    seen = set()
    for row in (data.get("matches") or [])[:_MAX_OPTIONS]:
        if not isinstance(row, dict):
            continue
        sw = switch(str(row.get("id") or ""))
        if sw is None or sw.key in seen:
            continue
        value = "" if intent == "ask" else " ".join(str(row.get("value") if row.get("value") is not None else "").split())
        if intent == "change" and not value:
            continue
        seen.add(sw.key)
        options.append((sw, value))
    if intent == "change" and len(options) > 1:
        options = [(sw, v) for sw, v in options if sw.parse(v)[0]] or options
    return Ask(intent, options, source="model") if options else None


# ---------------------------------------------------------------------------------------------------
# the card
# ---------------------------------------------------------------------------------------------------

def _b(name: str, telegram_mode: bool) -> str:
    """A setting's name in the card's words (the renderer makes the card's first line its bold header)."""
    return name


def _join(*parts: str) -> str:
    return "\n\n".join(p for p in parts if p)


def done_text(sw: Switch, value: Any, tg: bool) -> str:
    """The new state in a few words: "Suggestions on.", "Model for ordinary requests: Opus."."""
    word = sw.word(value)
    line = f"{_b(sw.name, tg)} {word.lower()}" if sw.kind == "bool" else f"{_b(sw.name, tg)}: {word}"
    return line + (" (after a restart)." if sw.restart else ".")


def kept_text(sw: Switch, tg: bool) -> str:
    """Not now: nothing changed, in a few words."""
    word = sw.word(sw.current())
    return f"{_b(sw.name, tg)} still {word.lower() if sw.kind == 'bool' else word}."


@dataclass
class Card:
    text: str
    buttons: List[Tuple[str, str]] = field(default_factory=list)       # (label, action)
    state: Optional[Dict[str, Any]] = None
    stacked: bool = False                                              # one button to a row (names)


def _single(sw: Switch, intent: str, raw: str, tg: bool) -> Card:
    """The card for one setting."""
    cur = sw.current()
    if intent == "ask":
        values = sw.offered(asking=True)
        return Card(_join(_b(sw.name, tg), sw.word(cur)),
                    [(sw.verb(v), f"o{i}") for i, v in enumerate(values)],
                    {"kind": "choose", "key": sw.key, "values": values} if values else None)
    ok, value = sw.parse(raw)
    if ok and sw.same(value, cur):
        return Card(_join(_b(sw.name, tg), f"Already {sw.word(cur).lower() if sw.kind == 'bool' else sw.word(cur)}."))
    if not ok:
        values = sw.offered()
        lines = [_b(sw.name, tg), sw.word(cur)]
        if sw.kind == "number" and sw.knob.get("min") is not None and sw.knob.get("max") is not None:
            lines.append(f"{sw.word(sw.knob['min'])} to {sw.word(sw.knob['max'])}")
        buttons = [(sw.verb(v), f"o{i}") for i, v in enumerate(values)]
        return Card(_join(*lines), buttons + ([(NOT_NOW, "no")] if buttons else []),
                    {"kind": "choose", "key": sw.key, "values": values} if values else None)
    return Card(_join(_b(sw.name, tg), f"{sw.word(cur)} → {sw.word(value)}"),
                [(sw.verb(value), "go"), (NOT_NOW, "no")],
                {"kind": "change", "key": sw.key, "value": value})


def render(ask: Ask, tg: bool) -> Card:
    if ask.intent == "secret":
        return Card(_join(_b(ask.secret or "Keys and tokens", tg), "Changed in the console."))
    if len(ask.options) == 1:
        sw, raw = ask.options[0]
        card = _single(sw, ask.intent, raw, tg)
    else:
        shared = {sw.verb(sw.parse(raw)[1]) for sw, raw in ask.options if sw.parse(raw)[0]} \
            if ask.intent == "change" else set()
        head = (f"{next(iter(shared))} which?" if len(shared) == 1 and
                all(sw.parse(raw)[0] for sw, raw in ask.options) else "Which one?")
        intents = ask.intents or [ask.intent] * len(ask.options)
        card = Card(_b(head, tg), [(sw.name, f"o{i}") for i, (sw, _raw) in enumerate(ask.options)] + [(NOT_NOW, "no")],
                    {"kind": "pick", "intent": ask.intent,
                     "options": [{"key": sw.key, "raw": raw, "intent": intent}
                                 for (sw, raw), intent in zip(ask.options, intents)]}, stacked=True)
    if ask.head:
        card.text = _join(ask.head, card.text)
        if card.state is not None:
            card.state["head"] = ask.head
    return card


def contract(token: str, card: Card) -> Any:
    """The setting card as card data (gate/cardcontract.py): its first part the header, the rest its words, its
    buttons with their data. The renderer lays out the rows."""
    from . import cardcontract
    head, _, rest = str(card.text or "").partition("\n\n")
    return cardcontract.Card(cardcontract.SETTING, header=head, body=rest.replace("\n\n", "\n"),
                             buttons=[cardcontract.Button(label, f"{PREFIX}{token}:{action}")
                                      for label, action in card.buttons], path="settingcard")


# ---------------------------------------------------------------------------------------------------
# state: one row per open card
# ---------------------------------------------------------------------------------------------------

def _load(store: Any, token: str) -> Optional[Dict[str, Any]]:
    try:
        raw = store.settings().get(STATE_KEY + token)
        state = json.loads(raw) if raw else None
    except (ValueError, TypeError):
        return None
    return state if isinstance(state, dict) else None


def _save(store: Any, token: str, state: Dict[str, Any]) -> None:
    store.set_setting(STATE_KEY + token, json.dumps(state, default=str))


def _prune(store: Any) -> None:
    """Cards older than a week are forgotten."""
    try:
        now = time.time()
        for name, raw in list(store.settings().items()):
            if not name.startswith(STATE_KEY):
                continue
            try:
                at = float(json.loads(raw).get("at") or 0)
            except (ValueError, TypeError, AttributeError):
                at = 0
            if now - at > 7 * 86400:
                store.clear_setting(name)
    except Exception:  # noqa: BLE001
        logger.debug("[settingcard] prune failed", exc_info=True)


def _open_for_chat(store: Any, chat: str) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    newest: Tuple[Optional[str], Optional[Dict[str, Any]]] = (None, None)
    for name, raw in store.settings().items():
        if not name.startswith(STATE_KEY):
            continue
        try:
            state = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if state.get("chat") == chat and state.get("status") == "open" and \
                (newest[1] is None or float(state.get("at") or 0) > float(newest[1].get("at") or 0)):
            newest = (name[len(STATE_KEY):], state)
    return newest


# ---------------------------------------------------------------------------------------------------
# sending, tapping, applying
# ---------------------------------------------------------------------------------------------------

def _shown(card: Card, tg: bool) -> str:
    """On Telegram the card as the renderer lays it out (the buttons carry the labels); elsewhere the words, the
    labels following as one line, to be typed back."""
    if tg:
        from . import cardcontract
        return cardcontract.render(contract("", card)).text
    if not card.buttons:
        return card.text
    return _join(card.text, " · ".join(label for label, _ in card.buttons))


def _prepare(session: Any, ask: Ask) -> Tuple[Card, str, Dict[str, Any]]:
    """The card for this chat, its open state saved when it has buttons: (card, shown text, meta)."""
    store = session.m.store
    tg = getattr(session, "mode", "") == "telegram"
    card = render(ask, tg)
    meta: Dict[str, Any] = {"_prepared_exact": True}
    if card.state is not None and card.buttons:
        _prune(store)
        token = _secrets.token_hex(4)
        state = dict(card.state)
        state.update(chat=getattr(session, "record_id", None) or session.chat_id, at=time.time(), status="open",
                     mode=getattr(session, "mode", ""), labels=[[label, action] for label, action in card.buttons],
                     text=_shown(card, tg))
        _save(store, token, state)
        meta["setting_card"] = token
    if tg:
        from . import cardcontract
        cardcontract.put(meta, cardcontract.render(contract(str(meta.get("setting_card") or ""), card)))
    logger.info("[settingcard] %s card (%s) for %s", ask.intent, ask.source,
                ", ".join(sw.key for sw, _ in ask.options) or "a secret")
    return card, _shown(card, tg), meta


async def send(session: Any, ask: Ask) -> bool:
    """The card, as his answer in this chat."""
    _card, shown, meta = _prepare(session, ask)
    return await session.send_to_sender(shown, role="answer", extra_meta=meta)


# ---------------------------------------------------------------------------------------------------
# a run that changes a setting (hosttools.admin_set_setting)
# ---------------------------------------------------------------------------------------------------

def _private_session(manager: Any, req: Any) -> Any:
    """His private chat for a card about this request: the chat it came from when that is his own direct
    chat on Telegram or iMessage, else his private Telegram chat, else None."""
    try:
        s = manager.get(req.chat_id)
        if s.mode in ("telegram", "imessage") and not s.in_group() and s.is_approver():
            return s
    except Exception:  # noqa: BLE001
        logger.debug("[settingcard] no session for the request's chat", exc_info=True)
    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    if not owner:
        return None
    s = manager.get(f"tg:{owner}")
    if s.mode != "telegram" or s.in_group() or not s.is_approver():
        s.mode = "telegram"
        s.reply_meta = {"sender": f"telegram:{owner}", "to": owner, "telegram_chat_id": owner,
                        "telegram_user_id": owner, "conversation_kind": "direct"}
    return s


def answers_his_message(manager: Any, req: Any) -> bool:
    """A run doing what he just asked in a chat: his own request, not a schedule's run, a follow-up timer,
    prepared work from a feed or a goal's check."""
    if req is None or getattr(req, "schedule_id", None):
        return False
    status = getattr(req, "status", None) or {}
    if status.get("followup_id") or "prepare" in status or status.get("goal_id"):
        return False
    try:
        return bool(manager._asked_by_owner(req))
    except Exception:  # noqa: BLE001
        return False


async def from_run(manager: Any, req: Any, key: str, value: Any) -> str:
    """A run asked to change a setting while answering his message: the same card goes to his private
    chat and nothing changes until he taps. The text returned tells the run exactly that, so it says
    nothing false and does not try another way."""
    raw = "" if value is None else str(value)
    secret = secret_name(key, raw)
    if secret:
        return "Not changed: keys, tokens and passwords are changed in the console only. Do not repeat the value."
    ask = for_key(key, raw)
    if ask is None:
        return "Not changed: there is no such setting."
    session = _private_session(manager, req)
    if session is None:
        return ("Not changed: a setting changes only when he taps the confirm card in his private chat, and that "
                "chat cannot be reached from this run. Tell him it is unchanged.")
    sw = ask.options[0][0]
    card, shown, meta = _prepare(session, ask)
    await manager.send(session.chat_id, shown, session.mode, {**(session.reply_meta or {}), **meta},
                       record=False, kind="reply")
    manager.store.add_message(getattr(session, "record_id", None) or session.chat_id, "outbound", shown, session.mode)
    tail = " Send him nothing more about this setting; the card is the message."
    if card.state is None or not card.buttons:
        return f"No change needed: {sw.name} is already {sw.word(sw.current())}. A card saying so is in his chat." + tail
    if card.state.get("kind") != "change":
        return (f"Not changed: {sw.name} does not take that value. A card with the values it does take is in his "
                "chat; it changes only if he taps one. Do not change it another way." + tail)
    new = card.state.get("value")
    return (f"Not changed yet. A confirm card is in his private chat: {sw.name}, {sw.word(sw.current())} → "
            f"{sw.word(new)}, with a {sw.verb(new)} button. It changes only when he taps it. Do not say it changed "
            "and do not change it another way." + tail)


def _apply(manager: Any, store: Any, sw: Switch, value: Any) -> None:
    """The change, through the function the console's own endpoint calls."""
    from ..console import api as console_api
    if sw.binding:
        change = console_api.bind_role_chat if value else console_api.unbind_role_chat
        change(store, {"name": sw.binding["role"], "chat": sw.binding["chat"]}, by="chat")
    elif sw.feed:
        from ..console import prepared
        prepared.set_feed(store, {"source": sw.feed, "on": bool(value)})
    elif sw.key == "GATE_SCHEDULES_PAUSED" and getattr(manager, "schedules", None) is not None:
        console_api.schedules_global(manager, {"paused": bool(value)})
    else:
        console_api.settings_set(store, {"name": sw.key, "value": value})
    gate_settings.invalidate()


@dataclass
class Outcome:
    card: Card
    result: str


def _act(manager: Any, token: str, state: Dict[str, Any], action: str, tg: bool) -> Outcome:
    """What one tap (or its typed label) does. The card is marked used before anything else, so a second
    tap finds it closed."""
    store = manager.store
    used = dict(state, status="done", done_at=time.time(), action=action)
    _save(store, token, used)
    head = str(state.get("head") or "")

    def with_head(card: Card) -> Card:
        card.text = _join(head, card.text)
        return card

    kind = state.get("kind")
    if action == "no":
        sw = switch(str(state.get("key") or ""), store)
        text = kept_text(sw, tg) if sw is not None and kind != "pick" else "Nothing changed."
        return Outcome(with_head(Card(text)), "dismissed")
    if kind == "pick":
        i = int(action[1:]) if action.startswith("o") else -1
        options = state.get("options") or []
        if not 0 <= i < len(options):
            return Outcome(with_head(Card("Nothing changed.")), "stale")
        sw = switch(str(options[i].get("key") or ""), store)
        if sw is None:
            return Outcome(with_head(Card("Nothing changed.")), "stale")
        card = _single(sw, str(options[i].get("intent") or state.get("intent") or "change"),
                       str(options[i].get("raw") or ""), tg)
        if card.state is not None and card.buttons:
            fresh = dict(state)
            fresh.update(card.state)
            fresh.update(status="open", at=time.time(), labels=[[label, act] for label, act in card.buttons])
            fresh.pop("options", None)
            card.text = _join(head, card.text)
            fresh["text"] = _shown(card, tg)
            _save(store, token, fresh)
            return Outcome(card, "picked")
        return Outcome(with_head(card), "picked")
    sw = switch(str(state.get("key") or ""), store)
    if sw is None:
        return Outcome(with_head(Card("Nothing changed.")), "stale")
    if kind == "change" and action == "go":
        value = state.get("value")
    elif kind == "choose" and action.startswith("o") and int(action[1:]) < len(state.get("values") or []):
        value = (state.get("values") or [])[int(action[1:])]
    else:
        return Outcome(with_head(Card("Nothing changed.")), "stale")
    if sw.kind == "bool":
        value = bool(value)
    try:
        _apply(manager, store, sw, value)
    except Exception as exc:  # noqa: BLE001 - a value the registry no longer takes: show what it takes
        logger.warning("[settingcard] %s not applied: %s", sw.key, type(exc).__name__)
        card = _single(sw, "change", "", tg)
        if card.state is not None and card.buttons:
            fresh = dict(state, **card.state, status="open", at=time.time(),
                         labels=[[label, act] for label, act in card.buttons])
            card.text = _join(head, card.text)
            fresh["text"] = _shown(card, tg)
            _save(store, token, fresh)
            return Outcome(card, "refused")
        return Outcome(with_head(card), "refused")
    logger.info("[settingcard] %s set from chat", sw.key)
    return Outcome(with_head(Card(done_text(sw, value, tg))), "applied")


async def _replace(manager: Any, row: Optional[Dict[str, Any]], chat_id: Any, message_id: Any, token: str,
                   card: Card) -> None:
    """The tapped message becomes the outcome: its words, and its buttons (none once it is settled), on
    Telegram and in its stored copy."""
    from .. import telegram
    from . import stalebuttons
    from . import cardcontract
    data = contract(token, card)
    rendered = cardcontract.render(data)
    async with stalebuttons.lock(chat_id, message_id):
        if row and row.get("id"):
            try:
                stored = manager.store.get_outbox(int(row["id"])) or row
                meta = stalebuttons.meta_of(stored)
                cardcontract.put(meta, rendered)
                manager.store.set_outbox_meta(int(row["id"]), meta)
                manager.store.set_outbox_text(int(row["id"]), rendered.text)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[settingcard] stored copy not updated: %s", type(exc).__name__)
        try:
            await telegram.edit_message(chat_id, message_id, rendered.text, buttons=rendered.keyboard or None,
                                        card=data)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[settingcard] could not edit the card: %s", type(exc).__name__)


async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """A tap on a setting card. Only the owner, in his own chat, on a card still open, once."""
    from .. import telegram
    from . import stalebuttons

    async def say(text: str = "") -> None:
        try:
            await telegram.answer_tap(t["id"], text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[settingcard] could not acknowledge a tap: %s", type(exc).__name__)

    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    if (not owner or str(t.get("from_id") or "") != owner or t.get("is_bot")
            or t.get("chat_type") != "private" or str(t.get("chat_id") or "") != owner):
        await say("Only the owner can answer this.")
        return {"result": "refused"}
    data = str(t.get("data") or "")
    m = _DATA_RE.match(data)
    row = manager.store.outbox_by_provider_id(f"tg:{owner}:{t.get('message_id')}") \
        if hasattr(manager.store, "outbox_by_provider_id") else None
    meta = stalebuttons.meta_of(row)
    token, action = m.groups() if m else ("", "")
    state = _load(manager.store, token) if m else None

    async def dead(answer: str, result: str) -> Dict[str, Any]:
        await say(answer)
        if row is not None:
            await stalebuttons.settle(manager, row, chat_id=owner, message_id=t.get("message_id"),
                                      drop=lambda b: cardcontract.data_of(b).startswith(PREFIX),
                                      force=True, html=False)
        return {"result": result}

    from . import cardcontract
    offered = cardcontract.offered(meta, data)
    if state is None or (row is not None and meta.get("setting_card") != token) or state.get("mode") != "telegram":
        return await dead("This action is no longer available.", "unknown")
    if state.get("status") != "open":
        # A second tap (the screen still showed the button): taken already.
        return await dead("Already handled.", "already")
    if row is not None and not offered:
        return await dead("This action is no longer available.", "unknown")
    if time.time() - float(state.get("at") or 0) > TTL:
        _save(manager.store, token, dict(state, status="expired"))
        return await dead("This action is no longer available.", "expired")
    out = _act(manager, token, state, action, True)
    await say()
    await _replace(manager, row, owner, t.get("message_id"), token, out.card)
    return {"result": out.result}


async def typed(manager: Any, session: Any, text: str) -> bool:
    """A button's label typed right after the card ("Turn on", "Not now", a setting's name): the same as
    the tap. Only the owner, in his private chat, on the card that is the last thing said there."""
    try:
        if session.in_group() or not session.is_approver():
            return False
    except Exception:  # noqa: BLE001 - a session that cannot say who it is: not a tap
        return False
    said = _norm(_clean(text)).rstrip(".!")
    if not said or len(said) > 60:
        return False
    store = manager.store
    chat = getattr(session, "record_id", None) or session.chat_id
    token, state = _open_for_chat(store, chat)
    if not state:
        return False
    action = next((a for label, a in state.get("labels") or [] if _norm(label) == said), None)
    if action is None:
        return False
    rows = store.history(chat, limit=6)
    if rows and rows[-1].get("kind") == "inbound":
        rows = rows[:-1]
    # The card must be the newest thing in this chat, or followed only by the bot's own words (a run's reply
    # after its card); anything he said after it means a bare label no longer points at it.
    found = False
    for row in reversed(rows[-3:]):
        if row.get("kind") == "outbound" and str(row.get("text") or "") == str(state.get("text") or ""):
            found = True
            break
        if row.get("kind") != "outbound":
            break
    if not found:
        return False
    if time.time() - float(state.get("at") or 0) > TTL:
        return False
    tg = getattr(session, "mode", "") == "telegram"
    out = _act(manager, token, state, action, tg)
    if tg:
        from . import stalebuttons
        await stalebuttons.settle_matching(
            manager, f'"setting_card": "{token}"',
            lambda meta, b: cardcontract.data_of(b).startswith(f"{PREFIX}{token}:"))
    meta: Dict[str, Any] = {"_prepared_exact": True}
    if out.card.buttons:
        meta["setting_card"] = token
        if tg:
            cardcontract.put(meta, cardcontract.render(contract(token, out.card)))
    shown = _shown(out.card, tg)
    if out.card.buttons:
        fresh = _load(store, token) or {}
        if fresh.get("status") == "open":
            _save(store, token, dict(fresh, text=shown))
    await session.send_to_sender(shown, role="answer", extra_meta=meta)
    return True

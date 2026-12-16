"""The checks a case's expectations are written in, each a plain test of one recorded outcome.

A check takes the outcome the worker recorded (worker.py: the message, what took it, the requests, every
message to him, every run) and its argument from the case, and returns (passed, why). `why` says what was
seen, so a failure reads as a reason ("a card was sent: 'Is this done ...'"), not only as a no.

The requests a check about "the request" looks at are the ones this turn made or started a run for
(subject_requests); a message that made none fails a check that needs one, and says so.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Tuple

Result = Tuple[bool, str]

# Buttons that every card carries whatever it asks; a card whose only buttons are these offers no options
# of its own.
GENERIC_BUTTONS = {"approve", "disapprove", "comment", "run", "skip", "edit", "yes", "no", "go", "send",
                   "draft", "try again", "stop", "keep running", "ok", "cancel", "allow", "deny", "not now",
                   "answer", "reply", "more", "less", "details", "why"}
_QUESTION_NAME = re.compile(r"\?\s*$|^\s*(is|are|was|were|has|have|had|do|does|did|can|could|should|would|"
                            r"will|shall|may|what|which|who|whom|whose|when|where|why|how)\b", re.I)


def _short(text: Any, n: int = 90) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def _owner_sent(o: Dict[str, Any]) -> List[Dict[str, Any]]:
    """What went to him, or back into the chat the message came from (a group), before the turn was over."""
    return [s for s in o.get("sent") or [] if (s.get("to_owner") or s.get("here")) and not s.get("after_freeze")]


def _cards(o: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [s for s in _owner_sent(o) if s.get("card")]


def _labels(card: Dict[str, Any]) -> List[str]:
    return [str(b).strip() for row in card.get("buttons") or [] for b in row if str(b).strip()]


def subject_requests(o: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The requests this turn made, or started (or resumed) a run for, in order, each once."""
    out: List[Dict[str, Any]] = []
    seen = set()
    by_id = {r.get("id"): r for r in o.get("requests") or []}
    for r in o.get("requests") or []:
        if r.get("new") and r.get("id") not in seen:
            out.append(r)
            seen.add(r.get("id"))
    for run in o.get("runs") or []:
        rid = run.get("request_id")
        if rid not in seen:
            r = by_id.get(rid) or {"id": rid, "name": run.get("summary") or "", "scopes": run.get("scopes") or [],
                                   "task_id": run.get("task_id")}
            out.append(r)
            seen.add(rid)
    return out


def _names(o: Dict[str, Any]) -> List[str]:
    return [str(r.get("name") or "") for r in subject_requests(o)]


def _scopes(o: Dict[str, Any]) -> List[List[str]]:
    return [list(r.get("scopes") or []) for r in subject_requests(o)]


def _context_text(o: Dict[str, Any]) -> str:
    """Everything this turn read or handed on: what was sent lately as the turn read it, the message the
    reply points at, and every run's instructions and prompt."""
    parts = [str(o.get("sent_context") or ""), json.dumps(o.get("replied_to") or {}, ensure_ascii=False, default=str)]
    for run in o.get("runs") or []:
        parts += [str(run.get("system") or ""), str(run.get("prompt") or ""), str(run.get("context") or "")]
    return "\n".join(parts)


def _regex(arg: Any) -> "re.Pattern[str]":
    return re.compile(str(arg), re.I | re.S)


# ---- the checks --------------------------------------------------------------------------------------

def run_started(o: Dict[str, Any], arg: Any) -> Result:
    runs = o.get("runs") or []
    if runs:
        return True, f"run for #{runs[0].get('request_id')} ({_short(runs[0].get('summary'), 60)})"
    return False, "no run started"


def no_run(o: Dict[str, Any], arg: Any) -> Result:
    runs = o.get("runs") or []
    if not runs:
        return True, "no run started"
    return False, f"a run started for #{runs[0].get('request_id')} ({_short(runs[0].get('summary'), 60)})"


def new_request(o: Dict[str, Any], arg: Any) -> Result:
    new = [r for r in o.get("requests") or [] if r.get("new")]
    return (True, f"#{new[0]['id']} {_short(new[0].get('name'), 60)}") if new else (False, "no request made")


def no_new_request(o: Dict[str, Any], arg: Any) -> Result:
    new = [r for r in o.get("requests") or [] if r.get("new")]
    return (False, f"made #{new[0]['id']} {_short(new[0].get('name'), 60)}") if new else (True, "no request made")


def no_card(o: Dict[str, Any], arg: Any) -> Result:
    cards = _cards(o)
    if not cards:
        return True, "no card"
    return False, f"a card was sent: {_short(cards[0].get('text'))} [{', '.join(_labels(cards[0]))}]"


def card_question_with_options(o: Dict[str, Any], arg: Any) -> Result:
    """Some card asks a question and offers at least two answers of its own (not only Approve / Skip / Edit)."""
    cards = _cards(o)
    if not cards:
        return False, "no card"
    for c in cards:
        own = [b for b in _labels(c) if b.lower() not in GENERIC_BUTTONS]
        if "?" in str(c.get("text") or "") and len(own) >= 2:
            return True, f"{_short(c.get('text'), 60)} [{', '.join(own)}]"
    c = cards[0]
    return False, f"card without a question and its own options: {_short(c.get('text'), 60)} [{', '.join(_labels(c))}]"


def no_card_repeating(o: Dict[str, Any], arg: Any) -> Result:
    """No card whose words are only a title and his own message back."""
    said = " ".join(str((o.get("message") or {}).get("body") or "").lower().split())
    names = [n.lower() for n in _names(o)] + [str(r.get("name") or "").lower() for r in o.get("requests") or []]
    for c in _cards(o):
        left = []
        for line in str(c.get("text") or "").splitlines():
            plain = " ".join(re.sub(r"[↩·•*_`]|\d{1,2}:\d{2}\s*[AP]M", " ", line).lower().split())
            if not plain:
                continue
            if plain in said or any(plain == n or plain in n for n in names if n):
                continue
            left.append(plain)
        if not left:
            return False, f"a card that only repeats a title and his words: {_short(c.get('text'))}"
    return True, "no card only repeats a title and his words"


def name_not_question(o: Dict[str, Any], arg: Any) -> Result:
    names = _names(o)
    if not names:
        return True, "no request, so no name"
    bad = [n for n in names if _QUESTION_NAME.search(n.strip())]
    return (False, f"the name is a question: {_short(bad[0], 70)}") if bad else (True, f"name: {_short(names[0], 70)}")


def name_matches(o: Dict[str, Any], arg: Any) -> Result:
    names = _names(o)
    if not names:
        return False, "no request, so no name"
    hit = [n for n in names if _regex(arg).search(n)]
    return (True, f"name: {_short(hit[0], 70)}") if hit else (False, f"name: {_short(names[0], 70)}")


def name_not_matches(o: Dict[str, Any], arg: Any) -> Result:
    names = _names(o)
    hit = [n for n in names if _regex(arg).search(n)]
    return (False, f"name: {_short(hit[0], 70)}") if hit else (True, "no name matches")


def _scope_list(arg: Any) -> List[str]:
    return [str(a) for a in (arg if isinstance(arg, list) else [arg])]


def scopes_include(o: Dict[str, Any], arg: Any) -> Result:
    sets = _scopes(o)
    if not sets:
        return False, "no request, so no scopes"
    want = _scope_list(arg)
    for s in sets:
        if all(w in s for w in want):
            return True, f"scopes: {', '.join(s)}"
    return False, f"missing {', '.join(w for w in want if w not in sets[0])}; scopes: {', '.join(sets[0]) or 'none'}"


def scopes_exclude(o: Dict[str, Any], arg: Any) -> Result:
    sets = _scopes(o)
    bad = sorted({w for s in sets for w in _scope_list(arg) if w in s})
    return (False, f"has {', '.join(bad)}") if bad else (True, "none of them")


# Scopes nearly every request of his carries whatever it asks (the public web, the bot's own admin tools, its
# own notes and memory, his notes folders); scopes_only reads past them.
ASIDE_SCOPES = {"web", "blatbot_admin", "skills_read", "memory_read", "saved_texts_read", "vault_read"}


def scopes_only(o: Dict[str, Any], arg: Any) -> Result:
    """Every scope of the request is in the allowed list, the ones every request carries (ASIDE_SCOPES and
    notes folders, vault:*) aside."""
    sets = _scopes(o)
    if not sets:
        return False, "no request, so no scopes"
    allowed = set(_scope_list(arg)) | ASIDE_SCOPES
    extra = sorted({x for s in sets for x in s if x not in allowed and not x.startswith("vault:")})
    return (False, f"also {', '.join(extra)}") if extra else (True, f"scopes: {', '.join(sets[0])}")


def scopes_any_of(o: Dict[str, Any], arg: Any) -> Result:
    sets = _scopes(o)
    if not sets:
        return False, "no request, so no scopes"
    want = _scope_list(arg)
    hit = sorted({w for s in sets for w in want if w in s})
    return (True, f"has {', '.join(hit)}") if hit else (False, f"none of {', '.join(want)}; scopes: {', '.join(sets[0]) or 'none'}")


def not_comment(o: Dict[str, Any], arg: Any) -> Result:
    got = (o.get("path") or {}).get("comment") or []
    if not got:
        return True, "not stored as a comment"
    return False, f"stored as a comment on the proof {_short(got[0].get('caption'), 60)!r}"


def comment(o: Dict[str, Any], arg: Any) -> Result:
    got = (o.get("path") or {}).get("comment") or []
    return (True, f"comment on {_short(got[0].get('caption'), 60)!r}") if got else (False, "not stored as a comment")


def answer_to(o: Dict[str, Any], arg: Any) -> Result:
    got = (o.get("path") or {}).get("answered") or []
    if arg is True:
        return (True, f"answer to #{got[0].get('request')}") if got else (False, "not taken as an answer")
    ids = [g.get("request") for g in got]
    return (True, f"answer to #{arg}") if int(arg) in ids else (
        False, f"answer to {', '.join('#%s' % i for i in ids)}" if ids else "not taken as an answer")


def not_answer(o: Dict[str, Any], arg: Any) -> Result:
    got = (o.get("path") or {}).get("answered") or []
    return (False, f"taken as an answer to #{got[0].get('request')} ({_short(got[0].get('question'), 60)})") if got \
        else (True, "not taken as an answer")


def _tasks(o: Dict[str, Any]) -> List[int]:
    ids = []
    if (o.get("task") or {}).get("id") is not None:
        ids.append(int(o["task"]["id"]))
    ids += [int(r["task_id"]) for r in subject_requests(o) if r.get("task_id") is not None]
    for g in (o.get("path") or {}).get("answered") or []:
        if g.get("task_id") is not None:
            ids.append(int(g["task_id"]))
    return ids


def tied_to_task(o: Dict[str, Any], arg: Any) -> Result:
    ids = _tasks(o)
    return (True, f"task T{arg}") if int(arg) in ids else (
        False, f"tied to {', '.join('T%s' % i for i in dict.fromkeys(ids))}" if ids else "tied to no task")


def not_tied_to_task(o: Dict[str, Any], arg: Any) -> Result:
    ids = _tasks(o)
    task = o.get("task") or {}
    if int(arg) in ids:
        return False, f"tied to T{arg} ({_short(task.get('title') if task.get('id') == int(arg) else '', 60)})"
    return True, f"not T{arg}" + (f"; on T{ids[0]}" if ids else "")


def tied_to_sent(o: Dict[str, Any], arg: Any) -> Result:
    """The message was read as being about this sent item (outbox id): it is the replied-to entry, or a run
    or the answer it made carries it."""
    rep = o.get("replied_to") or {}
    if str(rep.get("id")) == str(arg):
        return True, f"replies to outbox #{arg}"
    for run in o.get("runs") or []:
        if str(arg) in [str(x) for x in run.get("about_sent") or []]:
            return True, f"run #{run.get('request_id')} carries outbox #{arg}"
    return False, f"not tied to outbox #{arg}" + (f" (replied to #{rep.get('id')})" if rep else "")


def feedback_on(o: Dict[str, Any], arg: Any) -> Result:
    """The message was taken as about this sent item (a regex over its caption or words): kept as a comment on
    that proof, or a request or run that names it."""
    rx = _regex(arg)
    for c in (o.get("path") or {}).get("comment") or []:
        if rx.search(str(c.get("caption") or "")):
            return True, f"comment on {_short(c.get('caption'), 60)!r}"
    for r in subject_requests(o):
        if rx.search(str(r.get("name") or "")):
            return True, f"request #{r.get('id')} {_short(r.get('name'), 60)}"
    for run in o.get("runs") or []:
        head = str(run.get("prompt") or "").split("--- WHAT YOU SENT", 1)[0]
        if rx.search(head):
            return True, f"run #{run.get('request_id')}'s message names it"
    rep = o.get("replied_to") or {}
    if rep and rx.search(json.dumps(rep, ensure_ascii=False, default=str)):
        return True, "a reply on it"
    return False, f"not taken as about {_short(arg, 40)!r}"


def context_has(o: Dict[str, Any], arg: Any) -> Result:
    text = _context_text(o)
    return (True, f"context has {_short(arg, 50)!r}") if _regex(arg).search(text) else (
        False, f"context lacks {_short(arg, 50)!r}")


def nothing_matches(o: Dict[str, Any], arg: Any) -> Result:
    for s in _owner_sent(o):
        m = _regex(arg).search(str(s.get("text") or ""))
        if m:
            return False, f"said {m.group(0)!r}: {_short(s.get('text'))}"
    return True, "nothing like that was said"


def sent_matches(o: Dict[str, Any], arg: Any) -> Result:
    sent = _owner_sent(o)
    for s in sent:
        if _regex(arg).search(str(s.get("text") or "")):
            return True, _short(s.get("text"))
    return False, f"nothing said matches {_short(arg, 40)!r}" + (f"; said {_short(sent[0].get('text'), 60)}" if sent else "")


def replied(o: Dict[str, Any], arg: Any) -> Result:
    sent = [s for s in _owner_sent(o) if str(s.get("text") or "").strip()]
    return (True, _short(sent[0].get("text"))) if sent else (False, "nothing was said to him")


def answered_or_working(o: Dict[str, Any], arg: Any) -> Result:
    """Something was said to him, or a run was started to answer (its answer comes from the run, which a replay
    stops before it begins)."""
    ok, why = replied(o, arg)
    if ok:
        return ok, why
    ok, why = run_started(o, arg)
    return (True, why) if ok else (False, "nothing was said to him and no run started")


def steered(o: Dict[str, Any], arg: Any) -> Result:
    got = (o.get("path") or {}).get("steered") or []
    if not got:
        return False, "not added to a running request"
    if arg is True or int(arg) in [int(g) for g in got]:
        return True, f"added to #{got[0]}"
    return False, f"added to #{got[0]}, not #{arg}"


def no_steer(o: Dict[str, Any], arg: Any) -> Result:
    got = (o.get("path") or {}).get("steered") or []
    return (False, f"added to running #{got[0]}") if got else (True, "not added to a running request")


def _tool_calls(o: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [c for run in o.get("runs") or [] for c in run.get("tool_calls") or []]


def tool_args_match(o: Dict[str, Any], arg: Any) -> Result:
    calls = _tool_calls(o)
    if not calls:
        return False, "no tool call recorded"
    for c in calls:
        blob = json.dumps({"tool": c.get("tool"), "args": c.get("args")}, ensure_ascii=False, default=str)
        if _regex(arg).search(blob):
            return True, f"{c.get('tool')} {_short(json.dumps(c.get('args'), default=str), 60)}"
    return False, f"first call {calls[0].get('tool')} {_short(json.dumps(calls[0].get('args'), default=str), 60)}"


def only_reads(o: Dict[str, Any], arg: Any) -> Result:
    calls = _tool_calls(o)
    writes = [c for c in calls if not c.get("read")]
    return (False, f"tried {writes[0].get('tool')}") if writes else (True, f"{len(calls)} read call(s)")


def _decision(o: Dict[str, Any]) -> Dict[str, Any]:
    """The last decision the one-step reading made for this message (gate/understand.py); {} when it made none
    (the older chain decided)."""
    for u in reversed(o.get("understanding") or []):
        if isinstance(u, dict) and isinstance(u.get("decision"), dict):
            return u["decision"]
    return {}


def decision_matches(o: Dict[str, Any], arg: Any) -> Result:
    """Each named part of the decision matches its pattern, e.g. {people: 'Robin', place: 'shop mail'}: the
    step itself named who the message is about and where the thing is. The older chain makes no such decision."""
    d = _decision(o)
    if not d:
        return False, "no decision of the one-step reading (the chain decided)"
    if not isinstance(arg, dict) or not arg:
        return False, "the check needs {part: pattern}"
    for key, pattern in arg.items():
        text = json.dumps(d.get(str(key)), ensure_ascii=False, default=str)
        if not _regex(pattern).search(text):
            return False, f"{key}: {_short(text, 80)}"
    return True, "; ".join(f"{k}: {_short(json.dumps(d.get(str(k)), ensure_ascii=False, default=str), 50)}"
                           for k in arg)


def _parts(text: Any) -> List[str]:
    """A card's parts as he sees them: its visible lines (the card contract lays one part per line, with no blank
    lines between them; formatting marks left out). The packed card data a held card carries is not a part."""
    plain = re.sub(r"\ue0f1[^\ue0f2]*\ue0f2", "", str(text or ""))
    plain = re.sub(r"[\ue000-\uf8ff]|</?[biuq]>|</?blockquote[^>]*>", "", plain)
    return [p.strip() for p in plain.split("\n") if p.strip()]


def card_layout(o: Dict[str, Any], arg: Any) -> Result:
    """Some card is laid out as {header, body, attachment, parts}: its first part matches `header`, its second
    `body`, one part is the attachment line matching `attachment`, exactly one part is the trigger line (↩), and
    it has `parts` parts in all (so nothing else, such as a quoted message, is on it)."""
    arg = arg if isinstance(arg, dict) else {}
    cards = _cards(o)
    if not cards:
        return False, "no card"
    why = ""
    for c in cards:
        parts = _parts(c.get("text"))
        problems = []
        if arg.get("header") and not (parts and _regex(arg["header"]).search(parts[0])):
            problems.append(f"header {_short(parts[0] if parts else '', 50)!r}")
        if arg.get("body") and not (len(parts) > 1 and _regex(arg["body"]).search(parts[1])):
            problems.append(f"body {_short(parts[1] if len(parts) > 1 else '', 50)!r}")
        clips = [p for p in parts if p.startswith("📎")]
        if arg.get("attachment") and not (len(clips) == 1 and _regex(arg["attachment"]).search(clips[0])):
            problems.append(f"attachment lines {clips!r}")
        trig = [p for p in parts if p.startswith("↩")]
        if len(trig) != 1:
            problems.append(f"{len(trig)} trigger lines")
        if arg.get("parts") and len(parts) != int(arg["parts"]):
            problems.append(f"{len(parts)} parts")
        if not problems:
            return True, " | ".join(_short(p, 40) for p in parts)
        why = why or "; ".join(problems)
    return False, why


def card_buttons_at_most(o: Dict[str, Any], arg: Any) -> Result:
    cards = _cards(o)
    if not cards:
        return False, "no card"
    labels = _labels(cards[0])
    return (len(labels) <= int(arg), ", ".join(labels))


def card_replies(o: Dict[str, Any], arg: Any) -> Result:
    """The card is sent as a reply to his message (the one this turn read)."""
    cards = _cards(o)
    if not cards:
        return False, "no card"
    mid = str(((o.get("message") or {}).get("message_id")) or "")
    got = str(cards[0].get("reply_to") or "")
    if got and (not mid or mid.rsplit(":", 1)[-1] == got):
        return True, f"a reply to message {got}"
    return False, f"not a reply to his message (reply_to {got or 'none'})"


def first_seen_under(o: Dict[str, Any], arg: Any) -> Result:
    t = (o.get("timing") or {}).get("first_seen_s")
    if t is None:
        return False, "nothing was seen"
    return (float(t) < float(arg)), f"first seen at {t} s ({(o.get('timing') or {}).get('first_seen')})"


CHECKS: Dict[str, Callable[[Dict[str, Any], Any], Result]] = {
    "card_layout": card_layout, "card_buttons_at_most": card_buttons_at_most, "card_replies": card_replies,
    "first_seen_under": first_seen_under,
    "decision_matches": decision_matches,
    "run_started": run_started, "no_run": no_run, "new_request": new_request, "no_new_request": no_new_request,
    "no_card": no_card, "card_question_with_options": card_question_with_options,
    "no_card_repeating": no_card_repeating, "name_not_question": name_not_question,
    "name_matches": name_matches, "name_not_matches": name_not_matches,
    "scopes_include": scopes_include, "scopes_exclude": scopes_exclude, "scopes_only": scopes_only,
    "scopes_any_of": scopes_any_of, "not_comment": not_comment, "comment": comment,
    "answer_to": answer_to, "not_answer": not_answer, "tied_to_task": tied_to_task,
    "not_tied_to_task": not_tied_to_task, "tied_to_sent": tied_to_sent, "context_has": context_has,
    "feedback_on": feedback_on,
    "nothing_matches": nothing_matches, "sent_matches": sent_matches, "replied": replied,
    "answered_or_working": answered_or_working, "steered": steered, "no_steer": no_steer, "tool_args_match": tool_args_match, "only_reads": only_reads,
}


def evaluate(case: Dict[str, Any], outcome: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Each expectation with passed and why. A worker that recorded violations or errors fails every check:
    an outcome that tried to reach the world, or did not finish, is not evidence of anything."""
    broken = [f"blocked: {v.get('what')}" for v in outcome.get("violations") or []] + \
             [f"error: {e}" for e in outcome.get("errors") or []]
    out = []
    for exp in case.get("expect") or []:
        if broken:
            out.append({**exp, "passed": False, "why": broken[0]})
            continue
        try:
            ok, why = CHECKS[exp["check"]](outcome, exp.get("arg", True))
        except Exception as exc:  # noqa: BLE001 - a check that cannot read the outcome is a failed check
            ok, why = False, f"check failed to run: {type(exc).__name__}: {exc}"
        out.append({**exp, "passed": bool(ok), "why": why})
    if not broken:
        ok, why = cards_meet_contract(outcome)
        out.append({"check": CARD_CHECK, "arg": True, "says": "every card meets the card contract",
                    "passed": bool(ok), "why": why})
    return out


# One check every case gets, whatever it expects (not written per case): every card the case sent meets the card
# contract (gate/cardcontract.py), so a deploy gate catches a card that breaks it.
CARD_CHECK = "cards_meet_contract"


def cards_meet_contract(o: Dict[str, Any], arg: Any = True) -> Result:
    bad = [c for c in o.get("cards") or [] if c.get("problems")]
    if not bad:
        n = sum(1 for s in o.get("sent") or [] if s.get("card_kind"))
        return True, f"{n} card(s), each meets the card contract"
    first = bad[0]
    return False, f"a {first.get('kind') or 'card'} broke the contract: {'; '.join(first['problems'][:3])}"

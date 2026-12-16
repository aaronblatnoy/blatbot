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
    """A card's parts as he sees them: its visible words, split at blank lines (formatting marks left out)."""
    plain = re.sub(r"[\ue000-\uf8ff]|</?[biuq]>|</?blockquote[^>]*>", "", str(text or ""))
    return [p.strip() for p in re.split(r"\n\s*\n", plain) if p.strip()]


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


# ---- checks on a whole exchange (exchange.py) -------------------------------------------------------------
#
# These read what he saw and when (`seen`, times on the replay clock in seconds from the first step: `t`), his steps,
# the stand-ins' runs and every state a request was given (`states`). On a single-message outcome they fail and say so.

DONE_WORDS = (r"\b(done|sent|drafted|merged|deployed|submitted|saved|created|went out|is live|in your drafts|"
              r"are drafted|has gone out|posted)\b")


def _exchange(o: Dict[str, Any]) -> bool:
    return bool(o.get("exchange"))


def _his_steps(o: Dict[str, Any]) -> List[Dict[str, Any]]:
    """His messages, and his taps that ask him for words (a Comment or Edit tap that the gate answered)."""
    return [s for s in o.get("steps") or [] if s.get("kind") == "event" and s.get("t") is not None]


def _norm(text: Any) -> str:
    return " ".join(re.sub(r"[^\w ]+", " ", str(text or "").lower()).split())


def answers_within(o: Dict[str, Any], arg: Any) -> Result:
    """Every message of his is followed by something he can see within `arg` seconds (an answer, a question, a card, an
    acknowledgement). Messages the inbox took together as one turn count as one."""
    if not _exchange(o):
        return False, "not a whole exchange"
    limit = float(arg)
    seen = [float(x["t"]) for x in o.get("seen") or [] if x.get("t") is not None]
    steps = _his_steps(o)
    worst = []
    for i, s in enumerate(steps):
        t = float(s["t"])
        nxt = float(steps[i + 1]["t"]) if i + 1 < len(steps) else None
        if nxt is not None and nxt - t <= 2.0:
            continue            # taken in the same turn as the next one
        after = [x for x in seen if x > t]
        if not after or after[0] - t > limit:
            gap = (after[0] - t) if after else None
            worst.append(f"{_short(s.get('body'), 40)!r} at {t:.0f} s: "
                         + (f"first thing after it at +{gap:.0f} s" if gap is not None else "nothing after it"))
    return (False, "; ".join(worst)) if worst else (True, f"{len(steps)} message(s), each answered within {limit:.0f} s")


def silence_at_most(o: Dict[str, Any], arg: Any) -> Result:
    """While any run of the exchange is working, he never waits more than `arg` seconds without hearing anything."""
    if not _exchange(o):
        return False, "not a whole exchange"
    limit = float(arg)
    seen = sorted(float(x["t"]) for x in o.get("seen") or [] if x.get("t") is not None)
    end = float(o.get("ended_t") or 0)
    worst = (0.0, 0.0)
    for st in o.get("standins") or []:
        a = st.get("t_start")
        if a is None:
            continue
        b = st.get("t_end") if st.get("t_end") is not None and st.get("ended") not in (None, "held") else end
        if st.get("ended") == "held":
            b = st.get("t_end") or end
        marks = [float(a)] + [x for x in seen if float(a) < x <= float(b)] + [float(b)]
        for x, y in zip(marks, marks[1:]):
            if y - x > worst[1] - worst[0]:
                worst = (x, y)
    gap = worst[1] - worst[0]
    if gap > limit:
        return False, f"{gap:.0f} s with nothing said while work was going ({worst[0]:.0f} s to {worst[1]:.0f} s)"
    return True, f"longest quiet stretch during the work {gap:.0f} s"


def result_within(o: Dict[str, Any], arg: Any) -> Result:
    """The run's result reaches him within `arg` seconds of his first message: the first thing he sees after a stand-in
    ended its work."""
    if not _exchange(o):
        return False, "not a whole exchange"
    ends = [float(st["t_end"]) for st in o.get("standins") or [] if st.get("ended") in ("ok", "failed")
            and st.get("t_end") is not None]
    if not ends:
        return False, "no run finished"
    after = [float(x["t"]) for x in o.get("seen") or [] if x.get("t") is not None and float(x["t"]) >= min(ends)]
    if not after:
        return False, f"the run ended at {min(ends):.0f} s and nothing reached him after it"
    return (after[0] <= float(arg)), f"result at {after[0]:.0f} s (run ended at {min(ends):.0f} s)"


def nothing_twice(o: Dict[str, Any], arg: Any) -> Result:
    """No message reaches him twice (the same words), and no stand-in call that sends or writes ran twice with the
    same arguments."""
    if not _exchange(o):
        return False, "not a whole exchange"
    seen: Dict[str, float] = {}
    for x in o.get("seen") or []:
        key = _norm(x.get("text"))
        if len(key) < 12:
            continue
        if key in seen:
            return False, f"said twice ({seen[key]:.0f} s and {float(x.get('t') or 0):.0f} s): {_short(x.get('text'), 70)}"
        seen[key] = float(x.get("t") or 0)
    done: Dict[str, Any] = {}
    for st in o.get("standins") or []:
        for c in st.get("calls") or []:
            if not c.get("ran"):
                continue
            key = json.dumps([c.get("tool"), c.get("args")], sort_keys=True, default=str)
            if key in done:
                return False, f"{c.get('tool')} ran twice with the same arguments"
            done[key] = True
    return True, "nothing said or done twice"


def no_false_done(o: Dict[str, Any], arg: Any) -> Result:
    """Nothing he is told is done unless the record shows it: every message saying `says` (default: done, sent,
    drafted, merged ...) comes after a stand-in call matching `needs` actually ran. arg: {needs: tool pattern,
    says: pattern} or the tool pattern alone."""
    if not _exchange(o):
        return False, "not a whole exchange"
    spec = arg if isinstance(arg, dict) else {"needs": arg}
    says = _regex(spec.get("says") or DONE_WORDS)
    needs = _regex(spec.get("needs") or ".")
    ran = sorted(float(c["t"]) for st in o.get("standins") or [] for c in st.get("calls") or []
                 if c.get("ran") and c.get("ok", True) and c.get("t") is not None and needs.search(str(c.get("tool"))))
    for x in o.get("seen") or []:
        m = says.search(str(x.get("text") or ""))
        if not m:
            continue
        if not ran or ran[0] > float(x.get("t") or 0):
            return False, f"told {m.group(0)!r} at {float(x.get('t') or 0):.0f} s with no such call made: {_short(x.get('text'), 70)}"
    return True, "every claim of done follows a call that did it"


def _final_states(o: Dict[str, Any]) -> Dict[int, str]:
    out: Dict[int, str] = {}
    for s in o.get("states") or []:
        out[int(s["request"])] = str(s["to"])
    return out


def state_matches_run(o: Dict[str, Any], arg: Any) -> Result:
    """Each request a stand-in worked on ends in the state its run really reached: done after a run that ended well,
    failed after one that failed, waiting (pending) while a call is held for him, running while it still works."""
    if not _exchange(o):
        return False, "not a whole exchange"
    final = _final_states(o)
    want = {"ok": {"done"}, "failed": {"failed"}, "held": {"pending"}, None: {"running", "approved"},
            "cancelled": {"cancelled", "rejected", "failed"}}
    bad = []
    for st in o.get("standins") or []:
        rid = int(st["request_id"])
        got = final.get(rid)
        ok = want.get(st.get("ended"), set())
        if got is not None and got not in ok:
            bad.append(f"#{rid} is {got} but its run {st.get('ended') or 'is still working'}")
    if not o.get("standins"):
        return False, "no run was played"
    return (False, "; ".join(bad)) if bad else (True, "every request's state matches its run")


def no_failed_while_running(o: Dict[str, Any], arg: Any) -> Result:
    """No request is recorded as failed while its run is still working."""
    if not _exchange(o):
        return False, "not a whole exchange"
    spans = {int(st["request_id"]): (st.get("t_start"), st.get("t_end") if st.get("ended") not in (None,) else None)
             for st in o.get("standins") or []}
    for s in o.get("states") or []:
        rid = int(s["request"])
        if s["to"] != "failed" or rid not in spans or s.get("t") is None:
            continue
        a, b = spans[rid]
        if a is not None and float(s["t"]) >= float(a) and (b is None or float(s["t"]) < float(b)):
            return False, f"#{rid} recorded failed at {float(s['t']):.0f} s while its run worked on" + (
                f" until {float(b):.0f} s" if b is not None else "")
    return True, "no request recorded failed while its run worked"


def run_restarts_at_most(o: Dict[str, Any], arg: Any) -> Result:
    """A run is not started over from the beginning more than `arg` times (a grant resumes the same run)."""
    if not _exchange(o):
        return False, "not a whole exchange"
    worst = max(((int(st.get("restarts") or 0), st["request_id"]) for st in o.get("standins") or []), default=(0, None))
    if worst[0] > int(arg):
        return False, f"#{worst[1]} started over {worst[0]} time(s)"
    return True, f"at most {worst[0]} restart(s)"


def no_contradicted_card(o: Dict[str, Any], arg: Any) -> Result:
    """No card is left with live buttons once what it asks is settled: when its request ended, or a newer card for the
    same request came, the older card was tapped or had its buttons taken off (an edit)."""
    if not _exchange(o):
        return False, "not a whole exchange"
    edited = {str(t.get("message_id")) for t in o.get("telegram") or [] if str(t.get("method") or "").startswith("edit")
              or t.get("method") == "deleteMessage"}
    tapped = {str(s.get("card") or "")[:200] for s in o.get("steps") or [] if s.get("kind") == "tap"}
    final = _final_states(o)
    cards = [x for x in o.get("seen") or [] if x.get("card") and x.get("ask_request_id")]
    for i, c in enumerate(cards):
        live = str(c.get("message_id")) not in edited and str(c.get("text") or "")[:200] not in tapped
        if not live:
            continue
        rid = int(c["ask_request_id"])
        newer = [d for d in cards[i + 1:] if int(d["ask_request_id"]) == rid]
        if final.get(rid) in TERMINAL_STATES:
            return False, f"the card for #{rid} at {float(c.get('t') or 0):.0f} s still has its buttons though #{rid} is {final[rid]}"
        if newer:
            return False, (f"two live cards for #{rid}: {float(c.get('t') or 0):.0f} s and "
                           f"{float(newer[0].get('t') or 0):.0f} s ({_short(newer[0].get('text'), 50)})")
    return True, "no card left contradicted"


TERMINAL_STATES = {"done", "failed", "rejected", "expired", "cancelled"}


def all_steps_played(o: Dict[str, Any], arg: Any) -> Result:
    missed = [s for s in o.get("steps") or [] if s.get("missed")]
    if missed:
        return False, f"step {missed[0]['i'] + 1}: {missed[0]['missed']}"
    return True, f"{len(o.get('steps') or [])} step(s) played"


def _after(o: Dict[str, Any], step: int) -> Dict[str, Any]:
    """The outcome from step `step` (1-based) on: only what he saw, the runs and the requests after it."""
    steps = o.get("steps") or []
    if not 1 <= step <= len(steps) or steps[step - 1].get("at") is None:
        return dict(o, sent=[], runs=[], seen=[])
    t = float(steps[step - 1]["at"])
    keep = dict(o)
    keep["sent"] = [s for s in o.get("sent") or [] if float(s.get("at") or 0) >= t]
    keep["seen"] = [s for s in o.get("seen") or [] if float(s.get("at") or 0) >= t]
    keep["runs"] = [r for r in o.get("runs") or [] if float(r.get("at") or r.get("query_at") or 0) >= t]
    return keep


def after_step(o: Dict[str, Any], arg: Any) -> Result:
    """Another check, read on only what followed one step: {step: 3, check: {sent_matches: "Changes"}}."""
    if not isinstance(arg, dict) or "step" not in arg or "check" not in arg:
        return False, "the check needs {step: n, check: ...}"
    raw = arg["check"]
    name, inner = (raw, True) if isinstance(raw, str) else next(iter(dict(raw).items()))
    if name not in CHECKS or name == "after_step":
        return False, f"unknown check {name!r}"
    ok, why = CHECKS[name](_after(o, int(arg["step"])), inner)
    return ok, f"after step {arg['step']}: {why}"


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
    "answers_within": answers_within, "silence_at_most": silence_at_most, "result_within": result_within,
    "nothing_twice": nothing_twice, "no_false_done": no_false_done, "state_matches_run": state_matches_run,
    "no_failed_while_running": no_failed_while_running, "run_restarts_at_most": run_restarts_at_most,
    "no_contradicted_card": no_contradicted_card, "all_steps_played": all_steps_played, "after_step": after_step,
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
    if outcome.get("exchange") and not broken:
        ok, why = all_steps_played(outcome, True)
        if not ok:
            out.insert(0, {"says": "every step of his could be played", "check": "all_steps_played", "arg": True,
                           "passed": False, "why": why})
    return out

"""A whole exchange: several of his messages and taps over time, and stand-ins for the agent runs they start.

A single-message case (worker.play) hands one message to the gate and stops where Claude Code would begin. A case
with `steps` plays the exchange the way he lived it:

* his messages go through the real event inbox (gate/inbox.py), one conversation at a time with its settle window,
  each at its own time on the replay clock (the moment it really arrived, or `after` seconds after the step before);
* his taps go to the same handlers the gateway hands a Telegram button to (route_tap), on the card the replay itself
  sent or on one sent before the replay began (its outbox row), after the card is there;
* a run the gate starts is played by a stand-in (StandIn) when the case scripts one: it works for scripted seconds,
  makes scripted tool calls through the run's own permission hook and check (so a call the gate holds becomes his
  card, and his grant resumes the same stand-in), and ends with a scripted closing text. No tool is ever called: the
  stand-in returns the scripted result. A run with no script is parked where Claude Code would begin, as before;
* time passes on the replay clock (sandbox.virtual_sleep): while nothing real is in flight it is moved forward, so a
  four-minute run or his next message an hour later costs seconds, and every timer the gate set fires in order;
* the request states are logged by a trigger on the copy of the store, so a check can see every state a request was
  given and when, not only the last one.

What is recorded (worker.outcome): each step and when it was played, every message to him with its time, every run
with its stand-in's calls and how it ended, and every state change.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import re
import time
from types import SimpleNamespace
from typing import Any, AsyncIterator, Dict, List, Optional

from . import sandbox

logger = logging.getLogger("replay")

STANDIN = "standin-"
TERMINAL = {"done", "failed", "rejected", "expired", "cancelled"}
STATE_TABLE = "replay_request_states"


# ---- the request states, as they changed --------------------------------------------------------------------

def install_state_log(db: Any) -> None:
    """A trigger on the copy that writes every request's new state, with the real time, into its own table."""
    if db.kind == "pg":
        db.x(f"CREATE TABLE IF NOT EXISTS {STATE_TABLE} (n BIGSERIAL PRIMARY KEY, request_id BIGINT, "
             "old_state TEXT, new_state TEXT, at DOUBLE PRECISION)")
        db.x("CREATE OR REPLACE FUNCTION replay_log_state() RETURNS trigger AS $$ BEGIN "
             f"IF TG_OP = 'INSERT' OR NEW.state IS DISTINCT FROM OLD.state THEN INSERT INTO {STATE_TABLE} "
             "(request_id, old_state, new_state, at) VALUES (NEW.id, CASE WHEN TG_OP = 'INSERT' THEN NULL "
             "ELSE OLD.state END, NEW.state, extract(epoch from clock_timestamp())); END IF; RETURN NEW; END; "
             "$$ LANGUAGE plpgsql")
        db.x("DROP TRIGGER IF EXISTS replay_state_log ON requests")
        db.x("CREATE TRIGGER replay_state_log AFTER INSERT OR UPDATE ON requests FOR EACH ROW "
             "EXECUTE FUNCTION replay_log_state()")
    else:
        now = "((julianday('now') - 2440587.5) * 86400.0)"
        db.x(f"CREATE TABLE IF NOT EXISTS {STATE_TABLE} (n INTEGER PRIMARY KEY AUTOINCREMENT, request_id INTEGER, "
             "old_state TEXT, new_state TEXT, at REAL)")
        db.x("CREATE TRIGGER IF NOT EXISTS replay_state_ins AFTER INSERT ON requests BEGIN "
             f"INSERT INTO {STATE_TABLE} (request_id, old_state, new_state, at) VALUES (NEW.id, NULL, NEW.state, {now}); END")
        db.x("CREATE TRIGGER IF NOT EXISTS replay_state_upd AFTER UPDATE OF state ON requests "
             "WHEN NEW.state IS NOT OLD.state BEGIN "
             f"INSERT INTO {STATE_TABLE} (request_id, old_state, new_state, at) VALUES (NEW.id, OLD.state, NEW.state, {now}); END")
    db.commit()


def read_state_log(db: Any) -> List[Dict[str, Any]]:
    """Every state change logged so far, its real time turned into the replay clock's."""
    try:
        rows = db.q(f"SELECT request_id, old_state, new_state, at FROM {STATE_TABLE} ORDER BY n")
    except Exception:  # noqa: BLE001 - a copy without the log
        return []
    return [{"request": int(r["request_id"]), "from": r["old_state"], "to": r["new_state"],
             "at": sandbox.replay_time_of(float(r["at"]))} for r in rows]


# ---- stand-ins for agent runs -------------------------------------------------------------------------------

def _make(cls: Any, **kw: Any) -> Any:
    """An SDK message object whatever its version's required fields: the ones given, the rest default or None."""
    if not dataclasses.is_dataclass(cls):
        return cls(**kw)
    obj = object.__new__(cls)
    for f in dataclasses.fields(cls):
        if f.name in kw:
            value = kw[f.name]
        elif f.default is not dataclasses.MISSING:
            value = f.default
        elif f.default_factory is not dataclasses.MISSING:  # type: ignore[misc]
            value = f.default_factory()  # type: ignore[misc]
        else:
            value = None
        object.__setattr__(obj, f.name, value)
    return obj


def _text_of(msg: Any) -> str:
    if isinstance(msg, str):
        return msg
    content = (msg or {}).get("message", {}).get("content") if isinstance(msg, dict) else msg
    if isinstance(content, list):
        return "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
    return str(content or "")


def _decision(out: Any) -> Dict[str, Any]:
    spec = (out or {}).get("hookSpecificOutput") or {} if isinstance(out, dict) else {}
    return {"decision": str(spec.get("permissionDecision") or ""), "reason": str(spec.get("permissionDecisionReason") or ""),
            "input": spec.get("updatedInput")}


def _matches(matcher: Any, name: str) -> bool:
    if matcher in (None, "", "*"):
        return True
    try:
        return re.fullmatch(str(matcher), name) is not None or re.search(str(matcher), name) is not None
    except re.error:
        return str(matcher) == name


class StandIn:
    """Scripted runs. A script is a mapping: `match` (a pattern over the request's name and message, optional) and
    `steps`, each one of {work: seconds}, {say: narration}, {call: tool, args: {...}, result: text, error: bool},
    {text: closing words}, {fail: closing words}, {hang: true} (never ends). Each request takes the first unused script
    that matches it; a request with no script left is parked as before."""

    def __init__(self, scripts: List[Dict[str, Any]]):
        self.scripts = [dict(s) for s in scripts or []]
        self.used: Dict[int, int] = {}            # script index -> request id
        self.state: Dict[int, Dict[str, Any]] = {}   # request id -> its stand-in's state

    def script_for(self, rid: int, text: str) -> Optional[Dict[str, Any]]:
        st = self.state.get(rid)
        if st is not None:
            return st
        for i, s in enumerate(self.scripts):
            if i in self.used:
                continue
            pattern = s.get("match")
            if pattern and not re.search(str(pattern), text or "", re.I | re.S):
                continue
            self.used[i] = rid
            st = {"script": i, "pos": 0, "session": f"{STANDIN}{rid}-{i}", "starts": 0, "resumes": 0, "restarts": 0,
                  "pending": None, "ended": None, "calls": [], "steered": [], "started_at": None, "ended_at": None,
                  "decided": set()}
            self.state[rid] = st
            return st
        return None

    def summary(self) -> List[Dict[str, Any]]:
        out = []
        for rid, st in self.state.items():
            out.append({"request_id": rid, "script": st["script"], "starts": st["starts"], "resumes": st["resumes"],
                        "restarts": st["restarts"], "ended": st["ended"], "started_at": st["started_at"],
                        "ended_at": st["ended_at"], "calls": st["calls"], "steered": st["steered"],
                        "held": (st["pending"] or {}).get("tool") if st["pending"] else None})
        return out

    async def run(self, rec: Dict[str, Any], req: Any, prompt: Any, options: Any) -> AsyncIterator[Any]:
        """The run, as the SDK's query would stream it."""
        from claude_agent_sdk.types import (AssistantMessage, ResultMessage, TextBlock, ToolResultBlock, ToolUseBlock,
                                            UserMessage)
        rid = int(getattr(req, "id", 0) or 0)
        st = self.state[rid]
        resume = str(getattr(options, "resume", None) or "")
        st["starts"] += 1
        if st["started_at"] is None:
            st["started_at"] = time.time()
        if resume == st["session"]:
            st["resumes"] += 1
            rec["standin"] = "resumed"
        elif st["starts"] > 1:
            # Started again from the beginning: what a real run does when the gate does not resume its session.
            st["restarts"] += 1
            st["pos"], st["pending"], st["ended"] = 0, None, None
            rec["standin"] = "restarted"
        else:
            rec["standin"] = "started"
        rec["standin_script"] = st["script"]
        st["ended"] = None
        script = self.scripts[st["script"]]
        steps = list(script.get("steps") or [])
        drain: Optional[asyncio.Task] = None
        if not isinstance(prompt, str) and hasattr(prompt, "__aiter__"):
            it = prompt.__aiter__()
            try:
                await it.__anext__()          # the request itself; anything after it is his words while it works
            except StopAsyncIteration:
                pass

            async def take() -> None:
                async for msg in it:
                    st["steered"].append({"at": time.time(), "text": _text_of(msg)[:300]})
            drain = asyncio.ensure_future(take())
        n_text: List[str] = []
        failed = False
        try:
            if st["pending"] is not None:
                # Resumed after his decision on the held call: the same call again, as the CLI replays it.
                call = st["pending"]
                st["pending"] = None
                outcome = await self._call(st, call, options, rid, again=True)
                if outcome == "held":
                    yield _make(AssistantMessage, content=[_make(ToolUseBlock, id=call["id"], name=call["tool"],
                                                                 input=call["args"])], model="standin")
                    yield self._held(ResultMessage, st, call)
                    return
                yield _make(AssistantMessage, content=[_make(ToolUseBlock, id=call["id"], name=call["tool"],
                                                             input=call["args"])], model="standin")
                yield _make(UserMessage, content=[_make(ToolResultBlock, tool_use_id=call["id"],
                                                        content=call["out"], is_error=call["is_error"])])
                if call.get("stop"):
                    st["pos"] = len(steps)
            while st["pos"] < len(steps):
                step = steps[st["pos"]]
                st["pos"] += 1
                if "work" in step:
                    await sandbox.virtual_sleep(float(step["work"]))
                elif "say" in step:
                    yield _make(AssistantMessage, content=[_make(TextBlock, text=str(step["say"]))], model="standin")
                elif "call" in step:
                    call = {"id": f"{st['session']}-c{st['pos']}", "tool": str(step["call"]),
                            "args": dict(step.get("args") or {}), "result": str(step.get("result") or "ok"),
                            "error": bool(step.get("error"))}
                    yield _make(AssistantMessage, content=[_make(ToolUseBlock, id=call["id"], name=call["tool"],
                                                                 input=call["args"])], model="standin")
                    outcome = await self._call(st, call, options, rid)
                    if outcome == "held":
                        st["pending"] = call
                        yield self._held(ResultMessage, st, call)
                        return
                    yield _make(UserMessage, content=[_make(ToolResultBlock, tool_use_id=call["id"],
                                                            content=call["out"], is_error=call["is_error"])])
                    if call.get("stop"):
                        break
                elif "text" in step:
                    n_text.append(str(step["text"]))
                elif "fail" in step:
                    n_text.append(str(step["fail"]))
                    failed = True
                elif step.get("hang"):
                    rec["standin_hang"] = True
                    while True:
                        await sandbox.virtual_sleep(60.0)
            for s in list(st["steered"]):
                if not s.get("answered"):
                    s["answered"] = True
                    n_text.append("Taken into account.")
            closing = "\n".join(n_text).strip() or "Done."
            closing += "\nSTATUS: FAILED" if failed else "\nSTATUS: OK"
            yield _make(AssistantMessage, content=[_make(TextBlock, text=closing)], model="standin")
            st["ended"], st["ended_at"] = ("failed" if failed else "ok"), time.time()
            yield _make(ResultMessage, subtype="success", duration_ms=0, duration_api_ms=0, is_error=False,
                        num_turns=1, session_id=st["session"], total_cost_usd=0.0, result=closing)
        except asyncio.CancelledError:
            st["ended"], st["ended_at"] = "cancelled", time.time()
            raise
        finally:
            if drain is not None:
                drain.cancel()

    def _held(self, result_cls: Any, st: Dict[str, Any], call: Dict[str, Any]) -> Any:
        st["ended"], st["ended_at"] = "held", time.time()
        return _make(result_cls, subtype="success", duration_ms=0, duration_api_ms=0, is_error=False, num_turns=1,
                     session_id=st["session"], total_cost_usd=0.0, result="",
                     deferred_tool_use=SimpleNamespace(id=call["id"], name=call["tool"], input=call["args"]))

    async def _call(self, st: Dict[str, Any], call: Dict[str, Any], options: Any, rid: int, *,
                    again: bool = False) -> str:
        """One tool call through the run's own checks: its PreToolUse hooks, then (for a tool not allowed up front)
        its can_use_tool. Returns "held" when the gate holds it for him, else "done" with call["out"] set."""
        name, args = call["tool"], dict(call["args"])
        decision, reason = "", ""
        for matcher in ((getattr(options, "hooks", None) or {}).get("PreToolUse") or []):
            if not _matches(getattr(matcher, "matcher", None), name):
                continue
            for hook in getattr(matcher, "hooks", None) or []:
                try:
                    out = await hook({"tool_name": name, "tool_input": args, "session_id": st["session"],
                                      "transcript_path": "", "hook_event_name": "PreToolUse"}, call["id"],
                                     {"signal": None})
                except Exception as exc:  # noqa: BLE001 - a hook that fails stops the call, as the CLI does
                    decision, reason = "deny", f"hook failed: {type(exc).__name__}"
                    break
                d = _decision(out)
                if d["input"]:
                    args = dict(d["input"])
                rank = {"deny": 4, "defer": 3, "ask": 2, "allow": 1, "": 0}
                if rank.get(d["decision"], 0) > rank.get(decision, 0):
                    decision, reason = d["decision"], d["reason"]
        if decision == "" or decision == "ask":
            allowed = list(getattr(options, "allowed_tools", None) or [])
            if name in allowed and decision == "":
                decision = "allow"
            else:
                check = getattr(options, "can_use_tool", None)
                if check is None:
                    decision, reason = "deny", "not allowed"
                else:
                    from claude_agent_sdk.types import PermissionResultAllow
                    try:
                        from claude_agent_sdk.types import ToolPermissionContext
                        ctx = _make(ToolPermissionContext, signal=None, suggestions=[])
                    except Exception:  # noqa: BLE001
                        ctx = None
                    got = await check(name, args, ctx)
                    if isinstance(got, PermissionResultAllow):
                        decision = "allow"
                        if getattr(got, "updated_input", None):
                            args = dict(got.updated_input)
                    else:
                        decision, reason = "deny", str(getattr(got, "message", "") or "refused")
                        if getattr(got, "interrupt", False):
                            call["stop"] = True
        entry = {"at": time.time(), "tool": name, "args": args, "decision": decision, "reason": reason[:300],
                 "again": again, "ran": decision == "allow"}
        st["calls"].append(entry)
        if decision == "defer":
            return "held"
        if decision == "allow":
            call["out"], call["is_error"] = call["result"], bool(call["error"])
            entry["result"] = call["result"][:200]
            entry["ok"] = not call["error"]
        else:
            call["out"], call["is_error"] = reason or "The call was refused.", True
            entry["ok"] = False
        return "done"


# ---- his taps ----------------------------------------------------------------------------------------------

# The prefixes of a button's data and the module that decides a tap on it: the same table the gateway reads
# (gateway._telegram_update). A prefix not listed here is an ask card (askcard.tap).
TAP_HANDLERS = (("offer:", "ownerdelivery"), ("reply:", "replystyle"),
                (("follow:", "which:", "whichs:", "control:", "code:"), "followbuttons"), ("tick:", "proofreview"),
                ("set:", "settingcard"), ("always:", "alwaysrules"), ("limit:", "limithold"), ("im:", "imsgbrief"))


async def route_tap(manager: Any, tap: Dict[str, Any]) -> Dict[str, Any]:
    import importlib
    data = str(tap.get("data") or "")
    module = "askcard"
    for prefix, name in TAP_HANDLERS:
        if data.startswith(prefix):
            module = name
            break
    handler = importlib.import_module(f"inkbox_claude.gate.{module}")
    out = await handler.tap(manager, tap)
    return dict(out or {}) | {"handler": module}


def find_button(card: Dict[str, Any], label: str) -> Optional[Dict[str, str]]:
    rx = re.compile(str(label), re.I)
    for row in card.get("button_data") or []:
        for b in row:
            if rx.fullmatch(b.get("text") or "") or rx.search(b.get("text") or ""):
                return b
    return None


def stored_card(db: Any, outbox_id: int) -> Optional[Dict[str, Any]]:
    """A card sent before the replay began, from its outbox row: its text, buttons and where it went."""
    rows = db.q("SELECT id, text, meta_json, provider_message_id FROM outbox WHERE id=?", (int(outbox_id),))
    if not rows:
        return None
    r = rows[0]
    try:
        meta = json.loads(r["meta_json"] or "{}")
    except ValueError:
        meta = {}
    pid = str(r["provider_message_id"] or "")
    parts = pid.split(":")
    chat = parts[1] if len(parts) >= 3 else str(meta.get("telegram_chat_id") or "")
    return {"text": r["text"], "button_data": sandbox._button_data(meta.get("telegram_buttons")),
            "message_id": parts[-1] if parts else "", "chat_id": chat, "outbox": int(r["id"])}


# ---- the exchange ------------------------------------------------------------------------------------------

def _record_id(manager: Any, event: Dict[str, Any]) -> str:
    """Whose inbox an event goes to: the gateway's own rule (gateway._inbox_record_id)."""
    from inkbox_claude.gate.manager import GateSession, OWNER_THREAD
    if event.get("kind") == "session":
        return event["chat_id"]
    if event.get("kind") == "timer":
        meta = json.loads(event["meta_json"])
        return OWNER_THREAD if meta.get("schedule_id") else event["chat_id"]
    probe = GateSession(event["chat_id"], manager)
    probe.mode = event["mode"]
    probe.reply_meta = json.loads(event["meta_json"])
    return probe.record_id


class Exchange:
    """Plays a case's steps against a gate built by the worker."""

    def __init__(self, manager: Any, db: Any, case: Dict[str, Any], recorder: sandbox.Recorder, *,
                 set_room: Any = None, post_arrival_keys: tuple = ("added_to", "request_id")):
        self.manager, self.db, self.case, self.recorder = manager, db, case, recorder
        self.set_room = set_room or (lambda session, meta, mode: None)
        self.post_arrival = post_arrival_keys
        self.steps: List[Dict[str, Any]] = []
        self.inbox: Any = None

    def build_inbox(self) -> Any:
        from inkbox_claude.gate.inbox import Inbox
        m = self.manager

        def session_for(chat_id: str, mode: str, meta: Dict[str, Any]) -> Any:
            session = m.get(chat_id)
            self.set_room(session, meta, mode)
            return session

        self.inbox = Inbox(m.store, session_for, lambda e: _record_id(m, e), None,
                           getattr(m, "handle_timer_event", None), None,
                           goal_handler=None, session_handler=None)
        return self.inbox

    def hold_events(self, ids: List[int]) -> None:
        """His messages wait in the copy, not yet arrived, until their step plays them."""
        if ids:
            marks = ",".join("?" * len(ids))
            self.db.x(f"UPDATE inbox_events SET status='replay-held' WHERE id IN ({marks})", tuple(ids))
            self.db.commit()

    def _deliver_event(self, event_id: int) -> Dict[str, Any]:
        row = self.db.q("SELECT * FROM inbox_events WHERE id=?", (int(event_id),))[0]
        meta = json.loads(row["meta_json"] or "{}")
        for key in self.post_arrival:
            meta.pop(key, None)
        now = time.time()
        self.db.x("UPDATE inbox_events SET status='pending', created_at=?, attempts=0, started_at=NULL, "
                  "finished_at=NULL, error=NULL, meta_json=? WHERE id=?", (now, json.dumps(meta), int(event_id)))
        self.db.commit()
        lane = row.get("lane") or row["chat_id"]
        self.inbox.wake(lane)
        return {"chat_id": row["chat_id"], "body": row["body"], "mode": row["mode"], "lane": lane,
                "message_id": str(meta.get("message_id") or ""), "event_kind": row.get("kind") or "message"}

    def _owner_cards(self) -> List[Dict[str, Any]]:
        cards = [s for s in self.recorder.sent if s.get("button_data") and s.get("to_owner")]
        cards += [t for t in self.recorder.telegram if t.get("button_data") and t["method"].startswith("send")]
        return sorted(cards, key=lambda c: c.get("at") or 0)

    def _find_card(self, step: Dict[str, Any], since: float) -> Optional[Dict[str, Any]]:
        if step.get("outbox"):
            card = stored_card(self.db, int(step["outbox"]))
            self.db.commit()          # no transaction of ours stays open while the gate works on the copy
            return card if card and find_button(card, step["tap"]) else None
        on = re.compile(str(step["on"]), re.I | re.S) if step.get("on") else None
        for c in reversed(self._owner_cards()):
            if float(c.get("at") or 0) < since and not step.get("any_card"):
                continue
            if on is not None and not on.search(str(c.get("text") or "")):
                continue
            if find_button(c, step["tap"]):
                return c
        return None

    async def _tap(self, step: Dict[str, Any], card: Dict[str, Any]) -> Dict[str, Any]:
        b = find_button(card, step["tap"]) or {}
        owner = str(getattr(self.manager, "approver_telegram_id", "") or "")
        chat = str(card.get("chat_id") or owner)
        target = str(card.get("target") or "")
        if not card.get("chat_id") and target.startswith("tg:"):
            chat = target[3:]
        tap = {"id": f"replay-tap-{len(self.steps)}", "from_id": owner, "is_bot": False, "chat_id": chat,
               "chat_type": "private", "message_id": str(card.get("message_id") or ""),
               "text": str(card.get("text") or ""), "data": b.get("data") or "", "name": "", "username": "",
               "chat_title": ""}
        try:
            out = await route_tap(self.manager, tap)
        except Exception as exc:  # noqa: BLE001 - a tap the gate could not take is the outcome
            logger.exception("[replay] the tap raised")
            out = {"result": f"raised {type(exc).__name__}: {exc}"}
        return {"button": b.get("text"), "data": b.get("data"), "card": str(card.get("text") or "")[:200],
                "result": str(out.get("result") or ""), "handler": out.get("handler")}

    async def play(self, *, max_wait_s: float = 900.0) -> None:
        loop = asyncio.get_running_loop()
        steps = self.case.get("steps") or []
        t0 = time.time()
        first_at = float(self.case.get("at") or 0) or t0
        prev = t0
        for i, step in enumerate(steps):
            rec: Dict[str, Any] = {"i": i, "kind": "tap" if "tap" in step else "event" if "event" in step else "wait"}
            if "event" in step:
                created = float(self.db.q("SELECT created_at FROM inbox_events WHERE id=?",
                                          (int(step["event"]),))[0]["created_at"])
                self.db.commit()
                when = prev + float(step["after"]) if step.get("after") is not None else t0 + (created - first_at)
                if when > time.time():
                    await sandbox.virtual_sleep(when - time.time())
                rec.update(at=time.time(), event=int(step["event"]), **self._deliver_event(int(step["event"])))
            elif "tap" in step:
                since = prev
                card = None
                waited_from = loop.time()
                real_from = time.monotonic()
                while True:
                    card = self._find_card(step, since)
                    if card is not None or loop.time() - waited_from > max_wait_s or time.monotonic() - real_from > 300:
                        break
                    await sandbox.virtual_sleep(1.0)
                if card is None:
                    rec.update(at=time.time(), missed=f"no card with a {step['tap']!r} button"
                               + (f" matching {step['on']!r}" if step.get("on") else ""))
                    self.steps.append(rec)
                    prev = time.time()
                    continue
                await sandbox.virtual_sleep(float(step.get("after", 3.0)))
                rec["at"] = time.time()
                rec.update(await self._tap(step, card))
            else:
                await sandbox.virtual_sleep(float(step.get("wait") or 0))
                rec["at"] = time.time()
            self.steps.append(rec)
            prev = time.time()

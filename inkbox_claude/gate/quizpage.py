"""The LMS's quiz pages, driven by code. Run as its own process under the LMS connection's own
Python (the one with the browser), never imported by the gateway: one operation per run, a JSON
request on stdin and one JSON answer on stdout. gate/schoolwork.py is the only caller.

The connection's generic browser tools refuse every quiz page, on purpose. This file is the one
narrow way in, and each operation does only what its name says:

- status: read the quiz's summary page (time limit, attempts allowed and completed, whether an
  attempt is open), optionally with a screenshot of that page. Reads only.
- open:   start the attempt (only when attempts are unlimited and there is no time limit, unless
  the caller passes allow_limited, which only the approved submit of slice 2 does) or continue
  the one in progress, then read every question and its options. Answers nothing.
- fill:   continue the attempt in progress (never starts one) and select the given options, then
  read back what is checked and how many questions the page says are saved. Submits nothing.
- submit: continue the attempt, check that what is saved is exactly what was approved, press
  Submit Quiz and its confirmation, read the result, screenshot it, and read the summary again.
- history: read an assignment's submission history page (its rows) and screenshot it. Reads only.

The browser profile is the connection's own; the gateway has closed its own copy first and the
profile's lock file is taken here before the browser starts (or, for a dry run, a throw-away copy
of the profile is used and only status may run on it).
"""
from __future__ import annotations

import asyncio
import fcntl
import html as _html
import json
import os
import re
import shutil
import sys
import tempfile
import time

SUMMARY = "/d2l/lms/quizzing/user/quiz_summary.d2l?qi={qi}&ou={ou}"
ATTEMPT_FRAME = "quiz_attempt_page"
PROCTORED = re.compile(r"lockdown|respondus|proctor", re.I)


class Refused(Exception):
    """A step this file will not take, with the plain reason."""


def flat(text: str) -> list:
    return [x.strip() for x in str(text or "").split("\n") if x.strip()]


def plain(fragment: str) -> str:
    """The words of an LMS html fragment (it arrives escaped once or twice)."""
    return " ".join(re.sub(r"<[^>]+>", " ", _html.unescape(_html.unescape(fragment or ""))).split())


def same(a: str, b: str) -> bool:
    return plain(a).rstrip(". ").casefold() == plain(b).rstrip(". ").casefold()


def parse_summary(text: str, buttons: list) -> dict:
    """What the summary page says, as fields (never the page's raw text, which names the student)."""
    lines = flat(text)
    joined = " | ".join(lines)
    out = {"time_limit": None, "attempts_allowed": None, "completed": None, "in_progress": False,
           "due": "", "password": False, "proctored": False, "can_start": False, "can_continue": False,
           "title": ""}
    for i, line in enumerate(lines):
        if line.lower().startswith("summary - "):
            out["title"] = line[len("summary - "):].strip()
        if line.lower() == "time limit" and i + 1 < len(lines):
            value = lines[i + 1]
            out["time_limit"] = None if value.lower() in ("unlimited", "none", "no time limit") else value
    m = re.search(r"Allowed\s*-\s*(Unlimited|\d+)\s*,\s*Completed\s*-\s*(\d+)", joined, re.I)
    if m:
        out["attempts_allowed"] = None if m.group(1).lower() == "unlimited" else int(m.group(1))
        out["completed"] = int(m.group(2))
    out["in_progress"] = bool(re.search(r"Attempt\s+\d+\s+in progress", joined, re.I))
    m = re.search(r"Due on ([^|]+)", joined)
    out["due"] = m.group(1).strip() if m else ""
    out["password"] = bool(re.search(r"\bpassword\b", joined, re.I))
    out["proctored"] = bool(PROCTORED.search(joined))
    names = [str(b or "").strip().lower() for b in buttons]
    out["can_start"] = any(n.startswith("start quiz") for n in names)
    out["can_continue"] = any(n.startswith("continue quiz") for n in names)
    return out


def startable(s: dict, allow_limited: bool = False) -> str:
    """Why this attempt may not be started or continued by code ("" when it may)."""
    if s.get("password"):
        return "the quiz asks for a password"
    if s.get("proctored"):
        return "the quiz is proctored or needs a lockdown browser"
    if not (s.get("can_start") or s.get("can_continue")):
        return "the summary page offers no attempt to start or continue"
    if not allow_limited and s.get("time_limit"):
        return f"the quiz has a time limit ({s['time_limit']})"
    if not allow_limited and s.get("attempts_allowed") is not None:
        return f"the quiz allows {s['attempts_allowed']} attempt(s)"
    if s.get("completed") is None:
        return "the summary page did not show the attempt count"
    return ""


# Every question and its options, in page order, from inside the attempt frame. Option text lives in
# the html attribute of a d2l-html-block in the option's row; question text is every other block
# between one question's options and the next's.
READ_JS = r"""() => {
  const optionBlocks = new Set();
  const rowOf = el => el.closest('tr') || el.parentElement;
  for (const inp of document.querySelectorAll('input[type=radio],input[type=checkbox]')) {
    const row = rowOf(inp); const blk = row ? row.querySelector('d2l-html-block') : null;
    if (blk) optionBlocks.add(blk);
  }
  const out = []; let pending = []; let cur = null;
  for (const el of document.querySelectorAll('d2l-html-block,input,textarea,select')) {
    const tag = el.tagName.toLowerCase();
    if (tag === 'd2l-html-block') {
      if (!optionBlocks.has(el)) { pending.push(el.getAttribute('html') || ''); cur = null; }
      continue;
    }
    if (tag === 'input' && (el.type === 'radio' || el.type === 'checkbox')) {
      if (!cur || cur.name !== el.name) {
        cur = {name: el.name, kind: el.type, text: pending.join(' '), options: []};
        out.push(cur); pending = [];
      }
      const row = rowOf(el); const blk = row ? row.querySelector('d2l-html-block') : null;
      cur.options.push({id: el.id, html: blk ? (blk.getAttribute('html') || '') : (row ? row.innerText : ''),
                        checked: !!el.checked});
      continue;
    }
    if (tag === 'input' && ['hidden', 'button', 'submit'].includes(el.type)) continue;
    out.push({name: el.name || el.id, kind: tag === 'input' ? el.type : tag, text: pending.join(' '), options: []});
    pending = []; cur = null;
  }
  return out;
}"""


def questions_from(raw: list) -> list:
    out = []
    for n, q in enumerate(raw, start=1):
        text_html = str(q.get("text") or "")
        opts = q.get("options") or []
        out.append({
            "n": n, "kind": "choice" if q.get("kind") == "radio" else str(q.get("kind") or ""),
            "text": plain(text_html), "image": "<img" in text_html.lower()
            or any("<img" in str(o.get("html") or "").lower() for o in opts),
            "options": [plain(o.get("html") or "") for o in opts],
            "checked": [i for i, o in enumerate(opts) if o.get("checked")],
        })
    return out


async def _frame_texts(page) -> str:
    out = []
    for f in page.frames:
        try:
            t = await f.inner_text("body")
        except Exception:
            continue
        if t.strip():
            out.append(" | ".join(flat(t)))
    return " || ".join(out)


async def _buttons(page) -> list:
    names = []
    for f in page.frames:
        try:
            names += await f.eval_on_selector_all(
                "button,input[type=button],input[type=submit],d2l-button",
                "els => els.map(e => (e.innerText || e.value || e.getAttribute('text') || '').trim())")
        except Exception:
            continue
    return [n for n in names if n]


class Session:
    def __init__(self, req: dict):
        self.req = req
        self.base = str(req["base"]).rstrip("/")
        self.ctx = None
        self.page = None
        self._pw = None
        self._lock_fd = None
        self._copy = None

    async def __aenter__(self):
        from playwright.async_api import async_playwright
        profile = str(self.req["profile_dir"])
        if self.req.get("copy"):
            if self.req.get("op") not in ("status", "history"):
                raise Refused("a profile copy is for reading a page only")
            self._copy = tempfile.mkdtemp(prefix="quiz-copy-")
            shutil.copytree(profile, self._copy, dirs_exist_ok=True, ignore=shutil.ignore_patterns(
                "Singleton*", "Crashpad", "Cache", "Code Cache", "GPUCache", "*.tmp"))
            profile = self._copy
        else:
            self._take_lock(str(self.req["lock_path"]), float(self.req.get("lock_wait_s") or 90))
        self._pw = await async_playwright().start()
        self.ctx = await self._pw.chromium.launch_persistent_context(
            profile, channel="chromium", headless=True, viewport={"width": 1300, "height": 900},
            handle_sigterm=False, handle_sigint=False, handle_sighup=False)
        self.ctx.set_default_timeout(30000)
        self.page = self.ctx.pages[0] if self.ctx.pages else await self.ctx.new_page()
        return self

    async def __aexit__(self, *exc):
        try:
            if self.ctx is not None:
                await self.ctx.close()
            if self._pw is not None:
                await self._pw.stop()
        finally:
            if self._lock_fd is not None:
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
                os.close(self._lock_fd)
            if self._copy:
                shutil.rmtree(self._copy, ignore_errors=True)

    def _take_lock(self, path: str, wait: float) -> None:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._lock_fd = fd
                return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise Refused("the browser profile stayed in use")
                time.sleep(1.0)

    async def summary(self) -> dict:
        url = self.base + SUMMARY.format(qi=int(self.req["quiz_id"]), ou=int(self.req["course_id"]))
        await self.page.goto(url, wait_until="domcontentloaded", timeout=60000)
        for _ in range(30):     # a signed-in profile can pass through the identity provider first
            if self.page.url.startswith(self.base) and "quiz_summary" in self.page.url:
                break
            await self.page.wait_for_timeout(1000)
        if not (self.page.url.startswith(self.base) and "quiz_summary" in self.page.url):
            raise Refused("the LMS asked to sign in again")
        await self.page.wait_for_timeout(2500)
        text = await self.page.inner_text("body")
        return parse_summary(text, await _buttons(self.page))

    async def shot(self, name: str, full: bool = True) -> str:
        folder = str(self.req.get("shot_dir") or tempfile.gettempdir())
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"{name}-{int(time.time())}.png")
        await self.page.screenshot(path=path, full_page=full)
        return path

    async def enter(self, s: dict, *, start: bool) -> object:
        """Into the attempt: continue the one in progress, or (start=True) start one. Returns the
        question frame."""
        names = ("Continue Quiz",) + (("Start Quiz!", "Start Quiz") if start else ())
        for name in names:
            button = self.page.get_by_role("button", name=name)
            if await button.count():
                await button.first.click()
                break
        else:
            raise Refused("there is no attempt in progress to continue" if not start
                          else "the summary page offers no attempt to start")
        await self.page.wait_for_timeout(3000)
        if start:
            # Some quizzes confirm the start in a dialog.
            for name in ("Start Quiz", "OK", "Yes"):
                button = self.page.get_by_role("button", name=name, exact=True)
                if await button.count():
                    await button.first.click()
                    break
        for _ in range(30):
            frames = [f for f in self.page.frames if ATTEMPT_FRAME in f.url]
            if frames:
                await self.page.wait_for_timeout(3000)
                return frames[0]
            await self.page.wait_for_timeout(1000)
        raise Refused("the attempt page did not open")

    async def read(self, frame) -> dict:
        raw = await frame.evaluate(READ_JS)
        texts = await _frame_texts(self.page)
        m = re.search(r"(\d+)\s+of\s+(\d+)\s+questions?\s+saved", texts, re.I)
        pages = bool(re.search(r"\bPage\s+2\b", texts)) or bool(re.search(r"Next Page", texts, re.I))
        return {"questions": questions_from(raw), "saved": int(m.group(1)) if m else None,
                "total": int(m.group(2)) if m else None, "more_pages": pages}


async def op_status(s: Session) -> dict:
    out = {"summary": await s.summary()}
    if s.req.get("shot"):
        out["shot"] = await s.shot("quiz-summary")
    return out


async def op_open(s: Session) -> dict:
    summary = await s.summary()
    if summary.get("completed") and not summary.get("in_progress"):
        return {"summary": summary, "done": True}
    why = startable(summary, bool(s.req.get("allow_limited")))
    if why:
        raise Refused(why)
    frame = await s.enter(summary, start=not summary.get("in_progress"))
    return {"summary": summary, **await s.read(frame)}


async def op_fill(s: Session) -> dict:
    summary = await s.summary()
    if not summary.get("in_progress"):
        raise Refused("there is no attempt in progress to fill")
    frame = await s.enter(summary, start=False)
    before = await s.read(frame)
    qs = before["questions"]
    for a in s.req.get("answers") or []:
        n, idx, want = int(a["n"]), int(a["choice"]), str(a["text"])
        if not (1 <= n <= len(qs)) or qs[n - 1]["kind"] != "choice":
            raise Refused(f"question {n} is not a single-choice question on this page")
        opts = qs[n - 1]["options"]
        if not (0 <= idx < len(opts)) or not same(opts[idx], want):
            raise Refused(f"question {n}'s option no longer reads as approved")
        rows = await frame.evaluate(READ_JS)
        option_id = rows[n - 1]["options"][idx]["id"]
        if not rows[n - 1]["options"][idx]["checked"]:
            await frame.click(f'[id="{option_id}"]', force=True)
            await s.page.wait_for_timeout(1500)
    after = before
    for _ in range(20):
        after = await s.read(frame)
        if after["total"] and after["saved"] == after["total"]:
            break
        await s.page.wait_for_timeout(1000)
    return {"summary": summary, **after}


def checked_texts(questions: list) -> list:
    return [[q["options"][i] for i in q["checked"]] for q in questions]


async def _click(page, name: str) -> bool:
    for f in page.frames:
        button = f.get_by_role("button", name=name)
        try:
            if await button.count():
                await button.first.click()
                return True
        except Exception:
            continue
    return False


async def op_submit(s: Session) -> dict:
    want = [str(a["text"]) for a in s.req.get("answers") or []]
    summary = await s.summary()
    if not summary.get("in_progress"):
        raise Refused("there is no attempt in progress to submit")
    frame = await s.enter(summary, start=False)
    now = await s.read(frame)
    got = checked_texts(now["questions"])
    if len(got) != len(want) or any(len(g) != 1 or not same(g[0], w) for g, w in zip(got, want)):
        return {"summary": summary, "submitted": False, "mismatch": got,
                "error": "the saved answers are not the ones on the card"}
    if not now["total"] or now["saved"] != now["total"]:
        return {"summary": summary, "submitted": False,
                "error": f"only {now['saved']} of {now['total']} answers show as saved"}
    if not await _click(s.page, "Submit Quiz"):
        return {"summary": summary, "submitted": False, "error": "the page had no Submit Quiz button"}
    await s.page.wait_for_timeout(5000)
    confirm = await _frame_texts(s.page)
    if not re.search(r"about to submit|cannot return|submission confirmation", confirm, re.I):
        return {"summary": summary, "submitted": False, "error": "the confirmation page did not appear"}
    pressed = await _click(s.page, "Submit Quiz")
    result = ""
    for _ in range(25):
        await s.page.wait_for_timeout(1000)
        result = await _frame_texts(s.page)
        if re.search(r"saved and submitted|Attempt Score|submitted", result, re.I):
            break
    shot = await s.shot("quiz-result")
    score = re.search(r"Attempt Score\s*\|?\s*([\d.]+\s*/\s*[\d.]+(?:\s*-\s*[\d.]+\s*%)?)", result)
    written = re.search(r"Written\s+(.+?\d{1,2}:\d{2}\s*[AP]M)\s*-\s*(.+?\d{1,2}:\d{2}\s*[AP]M)", result)
    after = await s.summary()
    return {"summary": summary, "after": after, "pressed": pressed,
            "submitted": bool(re.search(r"saved and submitted", result, re.I)) or (
                after.get("completed") is not None and summary.get("completed") is not None
                and after["completed"] > summary["completed"]),
            "score": score.group(1).strip() if score else "",
            "written_end": written.group(2).strip() if written else "", "shot": shot}


HISTORY = "/d2l/lms/dropbox/user/folders_history.d2l?db={db}&grpid=0&isprv=0&bp=0&ou={ou}"
_HISTORY_ROW = re.compile(r"(\d{5,})\s+(.+?)\s+([A-Z][a-z]{2} \d{1,2}, \d{4} \d{1,2}:\d{2} [AP]M)")


async def op_history(s: Session) -> dict:
    """An assignment's submission history page (reads only): its rows and a screenshot."""
    url = s.base + HISTORY.format(db=int(s.req["assignment_id"]), ou=int(s.req["course_id"]))
    await s.page.goto(url, wait_until="domcontentloaded", timeout=60000)
    for _ in range(30):
        if s.page.url.startswith(s.base) and "folders_history" in s.page.url:
            break
        await s.page.wait_for_timeout(1000)
    if not (s.page.url.startswith(s.base) and "folders_history" in s.page.url):
        raise Refused("the LMS asked to sign in again")
    await s.page.wait_for_timeout(2500)
    text = await s.page.inner_text("body")
    rows = [{"id": m.group(1), "files": m.group(2).strip(), "date": m.group(3)}
            for m in _HISTORY_ROW.finditer(text)]
    out = {"submissions": rows}
    if s.req.get("shot"):
        out["shot"] = await s.shot("assignment-history")
    return out


OPS = {"status": op_status, "open": op_open, "fill": op_fill, "submit": op_submit, "history": op_history}


async def run(req: dict) -> dict:
    op = OPS.get(str(req.get("op")))
    if op is None:
        return {"ok": False, "error": "unknown operation"}
    try:
        async with Session(req) as s:
            out = await op(s)
        return {"ok": True, **out}
    except Refused as exc:
        return {"ok": False, "refused": True, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - the caller gets a plain reason, never a page dump
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc).splitlines()[0][:200] if str(exc) else ''}"}


def main() -> None:
    req = json.loads(sys.stdin.read() or "{}")
    if not req.get("base"):
        # The connection's own configuration names the site, the profile and its lock.
        from brightspace_mcp.config import load_config
        cfg = load_config()
        req.setdefault("base", cfg.base_url)
        req.setdefault("profile_dir", str(cfg.profile_dir))
        req.setdefault("lock_path", str(cfg.lock_path))
    print(json.dumps(asyncio.run(run(req)), default=str))


if __name__ == "__main__":
    main()

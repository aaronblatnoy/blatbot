"""Headless build evidence, delivered back to the request's own chat."""
from __future__ import annotations

import asyncio
import re
import shutil
import uuid
from pathlib import Path

TOOL = "mcp__host__send_proof"
RULE = (
    "BUILD PROOF. For a code change or visible build, automatically capture and send the actual result before saying done. "
    "Do not ask the owner to tap a button to capture it. Only report missing proof after automatic capture fails. "
    "Use send_proof with the live/local URL (headless Playwright only, never a visible browser), or "
    "with screenshot/video paths you captured. For motion or an interaction/flow include a short "
    "recording, with clicks/fills demonstrating the result; send_proof converts it to MP4. Inspect the "
    "screenshot first. Caption: a bold header of 4 to 10 words saying what changed and what happened (never one "
    "word, a bare name, a repository name or a label like 'Build proof'), then one line. Do not claim completion until proof "
    "is attached. When the request names its coding session's proof folder, look there first with Glob and Read and "
    "send what is there (send_proof with image/video paths); capture anew only what is not there. "
    "For a backend-only change, capture a meaningful API/test surface if available; "
    "otherwise explain in the completion why there is no meaningful visible surface. Never invent a URL."
)
DESCRIPTION = RULE + " Sends only to the verified owner's originating chat."
SCHEMA = {"type": "object", "properties": {
    "url": {"type": "string"}, "image": {"type": "string"}, "video": {"type": "string"},
    "caption": {"type": "string"}, "record_video": {"type": "boolean"},
    "actions": {"type": "array", "items": {"type": "object", "properties": {
        "selector": {"type": "string"}, "value": {"type": "string"},
        "action": {"type": "string", "enum": ["click", "fill"]}}, "required": ["selector", "action"]}}
}}


def required(req) -> bool:
    status = getattr(req, "status", None) or {}
    if status.get("proof_capture"):
        return False
    # Intent and inherited conversation text are not evidence of a build.
    code = status.get("code") or {}
    calls = status.get("tool_calls") or []
    confirm = status.get("confirm") or {}
    return bool(code.get("repo") or code.get("started_at") or
                "mcp__host__change_code" in calls or
                (confirm.get("tool") == "mcp__host__start_agent" and
                 (confirm.get("args") or {}).get("repo") and status.get("build_started")))


def running(req) -> bool:
    status = getattr(req, "status", None) or {}
    code = status.get("code") or {}
    return code.get("state") in ("running", "starting") or (
        getattr(req, "state", "") in ("approved", "running") and not code.get("state"))


def motion(req) -> bool:
    text = " ".join((str(getattr(req, "original_message", "") or ""),
                     str(getattr(req, "prompt", "") or ""),
                     str(((getattr(req, "status", None) or {}).get("code") or {}).get("change") or "")))
    return bool(re.search(r"\b(animations?|animate|motion|flows?|interactive|interactions?|opening|transitions?|multi-step)\b", text, re.I))


# A change shows on a screen when it touches a file a screen is made of: markup, styles, components, or anything in a
# folder that holds an interface. Tests, documents and generated files show nothing.
_SCREEN_FILE = re.compile(r"\.(?:tsx|jsx|vue|svelte|astro|html?|css|scss|sass|less|storyboard|xib|xaml|tscn)$", re.I)
_SCREEN_FOLDER = re.compile(r"(?:^|/)(?:frontend|web|ui|components|pages|views|screens|styles|templates|public)/"
                            r"[^\s]*\.(?:ts|js|mjs|swift|kt|dart|svg|png|jpe?g|webp|gif)$", re.I)
_NO_SCREEN = re.compile(r"(?:^|/)(?:tests?|__tests__|spec|e2e|docs?|fixtures|node_modules|dist|build)/|\.(?:test|spec)\.\w+$", re.I)


def shows_a_screen(files) -> bool:
    return any((_SCREEN_FILE.search(f) or _SCREEN_FOLDER.search(f)) and not _NO_SCREEN.search(f) for f in files or [])


def missing(req) -> str:
    evidence = (getattr(req, "status", None) or {}).get("proof") or {}
    if not required(req) or running(req):
        return ""
    files = ((getattr(req, "status", None) or {}).get("code") or {}).get("files")
    if files and not shows_a_screen(files):
        return ""           # nothing of it has a screen: a missing picture is not worth a word
    if evidence.get("nonvisual") and not re.search(
            r"\b(UI|frontend|page|website|dashboard|panel|animation|button|layout|screen)\b",
            str(getattr(req, "original_message", "") or ""), re.I):
        return ""
    if not evidence.get("images"):
        return "screenshot"
    if motion(req) and not evidence.get("videos"):
        return "short video"
    return ""


def build_name(req, store=None) -> str:
    """What a build is called, from the build itself: "the <repo> build: <its change>". The change is the
    code change's own summary (its PR), else the change it was asked to make, else the title of the task it
    belongs to; the repo is where it ran. Never the words of whatever message started the request: on
    2026-12-12 a capture request was titled by an unrelated message that happened to start the build. Each part whole (its first sentence), never cut."""
    status = getattr(req, "status", None) or {}
    code = status.get("code") or {}
    confirm = status.get("confirm") or {}
    args = confirm.get("args") or {}
    repo = " ".join(str(code.get("repo") or args.get("repo") or "").split())
    change = ""
    for value in (code.get("summary"), args.get("summary"), code.get("change"),
                  args.get("brief") if confirm.get("tool") == "mcp__host__start_agent" else ""):
        change = _first_sentence(value)
        if change:
            break
    if not change and store is not None:
        try:
            task_id = store.task_id_for_request(req.id)
            task = store.get_task(int(task_id)) if task_id else None
            change = _first_sentence((task or {}).get("title") if isinstance(task, dict) else getattr(task, "title", ""))
        except Exception:  # noqa: BLE001 - a name is help, never a reason to fail
            change = ""
    name = f"the {repo} build" if repo else "the build"
    return f"{name}: {change}" if change else name


def _first_sentence(text) -> str:
    from .askcard import first_sentence
    return first_sentence(str(text or "")).strip().rstrip(".")


def why_missing(req) -> str:
    """Why the missing piece is missing, in plain words: the session's own file that was refused (named, with the
    reason), a capture that did not succeed, or that the coding session saved none."""
    evidence = (getattr(req, "status", None) or {}).get("proof") or {}
    what = missing(req)
    if not what:
        return ""
    video = what == "short video"
    refused = [r for r in evidence.get("refused") or [] if isinstance(r, dict) and bool(r.get("video")) == video]
    if refused:
        return "; ".join(f"{r.get('name')} was not usable ({str(r.get('why') or 'unreadable').rstrip('.')})"
                         for r in refused[:3])
    if evidence.get("capture_failed"):
        return "capturing it did not succeed"
    return "the coding session saved none"


def card_line(req) -> str:
    """The one plain line a merge card carries when its proof is missing: what is missing and why. "" otherwise."""
    what = missing(req)
    if not what:
        return ""
    return f"{what[:1].upper() + what[1:]} missing: {why_missing(req)}."


def pending(req, store=None) -> tuple[str, dict]:
    what = missing(req)
    if not what:
        return "", {}
    # The header rule (gate/cardrules.py): what it is about and what happened, never a bare label.
    return (f"<b>The {what} is still missing</b>\n\n{card_line(req)}",
            {"_request_id": req.id, "action_request_id": req.id, "proof_capture": True,
             "reply_action": f"Capture and send the missing {what} of {build_name(req, store)}",
             "telegram_buttons": [[{"text": "Capture proof", "callback_data": "offer:go"},
                                   {"text": "Not now", "callback_data": "offer:no"}]]})


def check(path: str, *, video: bool = False) -> Path:
    """Every check `keep` makes on a proof file, without copying or storing anything (the validate-only send)."""
    source = Path(path).expanduser().resolve(strict=True)
    if not source.is_file() or source.stat().st_size > (45_000_000 if video else 10_000_000):
        raise ValueError("Proof file is missing or too large")
    if video:
        if source.suffix.lower() != ".mp4" or b"ftyp" not in source.read_bytes()[:32]:
            raise ValueError("Video proof must be MP4")
    else:
        from PIL import Image
        with Image.open(source) as image:
            image.verify()
    return source


IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
VIDEO_SUFFIXES = (".mp4",)
NONVISUAL_FILE = "nonvisual.txt"
MAX_IMAGES = 10      # said in the coding session's brief (gate/devwork.py); one more is named, never dropped silently
MAX_VIDEOS = 3


def scratch_roots(session_id: str) -> list:
    """The coding session's own scratch folders: Claude Code keeps a session's temporary files under
    <tmp>/claude-<uid>/<project>/<session id>/, and the session id is the one agentmux gave it (--session-id), so
    only that session's own folder matches, never another path on the box."""
    import os
    import tempfile
    sid = str(session_id or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F-]{16,64}", sid):
        return []
    try:
        uid = os.getuid()
    except AttributeError:
        return []
    out = []
    for tmp in dict.fromkeys(("/tmp", "/private/tmp", tempfile.gettempdir())):
        base = Path(tmp) / f"claude-{uid}"
        if base.is_dir():
            out += [p for p in base.glob(f"*/{sid}") if p.is_dir()]
    return out


def _inside(path: Path, roots) -> bool:
    for root in roots:
        try:
            if path.is_relative_to(Path(root).resolve()):
                return True
        except (OSError, ValueError):
            continue
    return False


def collect(folder, *, listed=(), roots=(), dest: Path, nonvisual: str = "", log_as: str = "") -> dict:
    """What a coding session left as proof, checked and kept before its worktree goes: every picture and recording
    in its proof `folder`, plus every path it `listed` (its proof.json) that lies inside `roots` (its worktree, its
    proof folder, its own scratch folder). Every file passes check(); one that does not is named in "refused" with
    why (and logged), and never takes the good ones with it. {"images", "videos", "refused", "folder"} and
    "nonvisual" when the session said there is no visible surface."""
    import logging
    log = logging.getLogger(__name__)
    folder = Path(folder) if folder else None
    allowed = [Path(r) for r in roots or ()] + ([folder] if folder else [])
    seen: list = []
    if folder and folder.is_dir():
        seen += sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES + VIDEO_SUFFIXES)
        note = folder / NONVISUAL_FILE
        if not nonvisual and note.is_file():
            nonvisual = note.read_text(errors="replace").strip()
    out = {"images": [], "videos": [], "refused": [], **({"folder": str(folder)} if folder else {})}

    def refuse(name: str, why: str, video: bool) -> None:
        log.warning("[proof] %s: %s not kept as proof: %s", log_as or "session", name, why)
        out["refused"].append({"name": name, "why": why, "video": video})

    for raw in listed or ():
        try:
            source = Path(str(raw)).expanduser().resolve()
        except (OSError, RuntimeError):
            refuse(Path(str(raw)).name, "its path could not be read", str(raw).lower().endswith(".mp4"))
            continue
        if not _inside(source, allowed):
            refuse(source.name, "it is outside the session's own folders", source.suffix.lower() in VIDEO_SUFFIXES)
            continue
        seen.append(source)
    for source in dict.fromkeys(p.resolve() for p in seen):
        video = source.suffix.lower() in VIDEO_SUFFIXES
        key = "videos" if video else "images"
        if len(out[key]) >= (MAX_VIDEOS if video else MAX_IMAGES):
            refuse(source.name, f"more than {MAX_VIDEOS if video else MAX_IMAGES} {key} were given", video)
            continue
        try:
            out[key].append(keep(str(source), dest, video=video))
        except Exception as exc:  # noqa: BLE001 - named, never silent
            refuse(source.name, str(exc) if isinstance(exc, ValueError) else f"it could not be read ({type(exc).__name__})",
                   video)
    if nonvisual:
        out["nonvisual"] = str(nonvisual)[:500]
    return out


def keep(path: str, root: Path, *, video: bool = False) -> str:
    """Verify local evidence and copy it before coding-worktree cleanup."""
    source = check(path, video=video)
    root.mkdir(parents=True, exist_ok=True)
    dest = root / (uuid.uuid4().hex + source.suffix.lower())
    shutil.copyfile(source, dest)
    return str(dest)


async def capture(url: str, root: Path, record: bool, actions: list) -> dict:
    """A private headless context; no shared browser/profile or visible windows."""
    if not re.match(r"^https?://", url):
        raise ValueError("Give the HTTP(S) URL used by the build")
    from playwright.async_api import async_playwright
    root.mkdir(parents=True, exist_ok=True)
    image = root / (uuid.uuid4().hex + ".png")
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            context = await browser.new_context(viewport={"width": 1280, "height": 800},
                                                **({"record_video_dir": str(root)} if record else {}))
            page = await context.new_page()
            await page.goto(url, wait_until="networkidle", timeout=30000)
            for action in actions[:12]:
                locator = page.locator(action["selector"])
                if action["action"] == "fill":
                    await locator.fill(action.get("value", ""), timeout=5000)
                else:
                    await locator.click(timeout=5000)
            await page.screenshot(path=str(image), full_page=True)
            video = page.video
            if record:
                await page.wait_for_timeout(3000)
            await context.close()
            result = {"images": [str(image)], "videos": []}
            if record and video:
                source = await video.path()
                dest = root / (uuid.uuid4().hex + ".mp4")
                proc = await asyncio.create_subprocess_exec(
                    "ffmpeg", "-y", "-i", source, "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(dest), stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL)
                await asyncio.wait_for(proc.wait(), 45)
                if proc.returncode:
                    raise ValueError("Could not convert proof recording to MP4")
                result["videos"] = [str(dest)]
            return result
        finally:
            await browser.close()


async def send(args, manager, request, log=None):
    if not manager or not request or not manager._asked_by_owner(request):
        return "Build proof is available only for the owner's own request."
    if (request.status or {}).get("proof_capture"):
        request = manager.store.get_request((request.status or {}).get("action_parent_id"))
        if not request or not manager._asked_by_owner(request) or running(request):
            return "The original build is unavailable or still running."
    from . import destination, imagetool, outcomes, replystyle
    root = imagetool.GENERATED_DIR / "proof"
    try:
        evidence = await capture(args["url"], root, bool(args.get("record_video")), args.get("actions") or []) if args.get("url") else {"images": [], "videos": []}
        for key, video in (("image", False), ("video", True)):
            if args.get(key):
                evidence["videos" if video else "images"].append(keep(args[key], root, video=video))
        if not evidence["images"]:
            return "A screenshot is required. Give url or image."
        if motion(request) and not evidence["videos"]:
            return "This change has motion or a flow. Include a short video."
        dest = outcomes.resolve(manager, request, "requester", None)
        caption_lines = [line.strip() for line in str(args.get("caption") or "").splitlines() if line.strip()]
        given = caption_lines[0] if caption_lines and re.fullmatch(r"<b>[^<>]{1,60}</b>", caption_lines[0]) else ""
        description = (caption_lines[1] if given and len(caption_lines) > 1 else
                       caption_lines[-1] if caption_lines and caption_lines[-1] != given else "The result is shown here.")
        # The header rule (gate/cardrules.py): the run's header when it says what changed and what happened, else
        # one made from the caption's line and the change it proves (never "Build proof").
        from . import cardrules
        header = "<b>" + cardrules.fixed_header(given[3:-4] if given else "", description,
                                                summary=build_name(request, manager.store),
                                                kind="proof", where=f"#{request.id} proof") + "</b>"
        caption = header + "\n\n" + replystyle.plain(description)      # whole: nothing he reads is cut
        result = await manager.send(dest["target"], caption, dest["mode"], {
            **dest["meta"], "generated_images": evidence["images"], "generated_videos": evidence["videos"],
            "photo_caption": True, "_reply_shaped": True, "_build_proof": True, "_request_id": request.id,
            destination.TALK: True},
            chat_id=dest["record"], record=False)
        if result is None or (isinstance(result, dict) and result.get("suppressed")):
            return "Proof delivery was not confirmed. Try again before claiming completion."
        fresh = manager.store.get_request(request.id) or request
        old = (fresh.status or {}).get("proof") or {}
        sent = evidence["images"] + evidence["videos"]
        evidence = {k: list(dict.fromkeys(old.get(k, []) + evidence[k])) for k in ("images", "videos")}
        # Already in front of him: a merge card laid out again after this does not attach them a second time.
        evidence["shown"] = list(dict.fromkeys(list(old.get("shown") or []) + sent))
        if old.get("folder"):
            evidence["folder"] = old["folder"]
        manager.store.set_state(request.id, fresh.state, status={**(fresh.status or {}), "proof": evidence})
        if log is not None:
            log["proof"] = evidence
        return "Proof delivered to the originating chat."
    except Exception as exc:
        return f"Proof not delivered ({type(exc).__name__}). Capture valid local media or retry the build URL."


def main():
    """CLI for detached coding agents: capture without a visible browser."""
    import argparse
    import json
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--video", action="store_true")
    parser.add_argument("--out", default="proof.json")
    args = parser.parse_args()
    dest = Path(args.out).resolve()
    result = asyncio.run(capture(args.url, dest.parent / ".proof", args.video, []))
    dest.write_text(json.dumps(result))


if __name__ == "__main__":
    main()

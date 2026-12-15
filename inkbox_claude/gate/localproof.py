"""Proof from a local build tool, sent THROUGH the gateway so it is kept in the Outbox.

2026-12-12: build workers posted two screenshots and a clip to the owner with the bot's token,
straight to Telegram's sendPhoto / sendVideo. The gateway never saw them, so nothing that read his
next message knew they existed (gate/sentcontext.py). Everything the bot's
account sends goes through the gateway now: a local tool hands the gateway a file, a caption and an
`about` line (what it shows and what work it belongs to), and the gateway sends it the way its own
proof path does (gate/proof.py: one photo or clip with its caption) and keeps the row.

How a local tool reaches it. The same way the console link does (CONSOLE_LINK_SOCKET): a Unix socket
the gateway opens with mode 600, so only the bot's own user on this machine can connect. Loopback TCP is
never used: the public tunnel arrives on 127.0.0.1, so a "loopback only" HTTP route would be reachable
from outside. No secret is added. The socket serves two routes (POST /proof, POST /reviews) on an app of its
own; the public app has no such route. A request that did not arrive on the socket is refused (404).

Where it goes. Only ever the owner's own private chat (Telegram, or his iMessage chat when he has no
Telegram chat with the bot). A request that names any other destination is refused, and none is read.

    socket   GATE_LOCAL_SOCKET, default $INKBOX_CLAUDE_HOME/local.sock ("off" turns it off)
    request  POST /proof  {"path": "/abs/file", "caption": "...", "about": "...", "kind": "photo|clip|file",
                           "tick": {"deliverable": "<title start>", "box": "<box start>"}}   (tick is optional)
    answer   {"ok": true, "message_id": "6690", "outbox_id": 1193} or {"ok": false, "error": "..."}
    request  POST /reviews {}   every proof that carries the buttons, newest first, with their state and
                                his comments (gate/proofreview.py)

Every photo or clip proof on Telegram goes with Approve and Disapprove under it. With a `tick` Approve
ticks that box of that deliverable in the checklist bot as the owner's own account; without one Approve only
marks the proof approved (gate/proofreview.py).

From a shell (the replacement proof scripts call this):

    python localproof.py <file> "<caption>" [--about "<what it shows, and the work it belongs to>"] [--kind clip]
                         [--deliverable "<title start>" --box "<box start>"]
    python localproof.py --reviews

The client half (send_local, main) is standard library only, so the file runs on its own as a script.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import uuid
from http.client import HTTPConnection
from pathlib import Path
from typing import Any, Dict, Optional

SOCKET_ENV = "GATE_LOCAL_SOCKET"
ROUTE = "/proof"
REVIEWS_ROUTE = "/reviews"
OWNER = "owner"
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif")
VIDEO_SUFFIXES = (".mp4",)
FILE_MAX = 10 * 1024 * 1024          # Telegram's document cap as the gateway sends it
KINDS = ("photo", "clip", "file")


class Refused(ValueError):
    """A request this route will not carry out (the reason is safe to show the caller)."""


def socket_path() -> str:
    """Where the socket is, or "" when it is off."""
    raw = (os.getenv(SOCKET_ENV) or "").strip()
    if raw.lower() in ("0", "off", "false", "no"):
        return ""
    if raw:
        return raw
    home = os.getenv("INKBOX_CLAUDE_HOME") or str(Path.home() / ".inkbox-claude")
    return str(Path(home) / "local.sock")


# --- the client (standard library only) ----------------------------------------------------------

class _UnixHTTP(HTTPConnection):
    def __init__(self, path: str, timeout: float = 120.0):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


def send_local(path: str, caption: str, *, about: str = "", kind: str = "", tick: Optional[Dict[str, str]] = None,
               sock: Optional[str] = None, timeout: float = 120.0) -> Dict[str, Any]:
    """Ask the running gateway to send one proof file to the owner. Never raises: the answer says."""
    payload: Dict[str, Any] = {"path": str(Path(path).expanduser().resolve()), "caption": caption or "",
                               "about": about or "", "kind": kind or ""}
    if tick:
        payload["tick"] = dict(tick)
    return _post(ROUTE, payload, sock, timeout)


def reviews_local(sock: Optional[str] = None, timeout: float = 30.0) -> Dict[str, Any]:
    """The proofs that carry Approve / Disapprove, as the gateway keeps them. Never raises."""
    return _post(REVIEWS_ROUTE, {}, sock, timeout)


def _post(route: str, payload: Dict[str, Any], sock: Optional[str], timeout: float) -> Dict[str, Any]:
    where = sock or socket_path()
    if not where:
        return {"ok": False, "error": "the gateway's local socket is off"}
    body = json.dumps(payload).encode()
    try:
        conn = _UnixHTTP(where, timeout=timeout)
        conn.request("POST", route, body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
    except OSError as exc:
        return {"ok": False, "error": f"could not reach the gateway ({type(exc).__name__})"}
    try:
        out = json.loads(raw or b"{}")
    except ValueError:
        out = {}
    if not isinstance(out, dict):
        out = {}
    out.setdefault("ok", False)
    if not out["ok"]:
        out.setdefault("error", f"the gateway answered {resp.status}")
    return out


def main(argv: Optional[list] = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Send one proof file to the owner through the gateway.")
    parser.add_argument("path", nargs="?")
    parser.add_argument("caption", nargs="?")
    parser.add_argument("--about", default="", help="what it shows, and the work it belongs to")
    parser.add_argument("--kind", default="", choices=("",) + KINDS)
    parser.add_argument("--deliverable", default="", help="start of the checklist deliverable's title")
    parser.add_argument("--box", default="", help="start of the box's text; with --deliverable, Approve ticks that box")
    parser.add_argument("--reviews", action="store_true", help="print the proofs that carry Approve / Disapprove and exit")
    parser.add_argument("--socket", default="")
    args = parser.parse_args(argv)
    if args.reviews:
        out = reviews_local(sock=args.socket or None)
        print(json.dumps(out, indent=1, ensure_ascii=False))
        return 0 if out.get("ok") else 1
    if args.path is None or args.caption is None:
        parser.error("give the file and its caption")
    if bool(args.deliverable.strip()) != bool(args.box.strip()):
        parser.error("--deliverable and --box go together")
    tick = {"deliverable": args.deliverable, "box": args.box} if args.deliverable.strip() else None
    out = send_local(args.path, args.caption, about=args.about, kind=args.kind, tick=tick, sock=args.socket or None)
    # The same line the old scripts printed: ok, the message id, and the reason when it failed.
    print(bool(out.get("ok")), out.get("message_id"), "" if out.get("ok") else out.get("error", ""))
    return 0 if out.get("ok") else 1


# --- the gateway side ----------------------------------------------------------------------------

def kind_for(path: Path, kind: str = "") -> str:
    kind = (kind or "").strip().lower()
    kind = {"video": "clip", "image": "photo", "screenshot": "photo", "document": "file"}.get(kind, kind)
    if kind and kind not in KINDS:
        raise Refused(f"kind must be one of {', '.join(KINDS)}")
    suffix = path.suffix.lower()
    if kind == "clip" or (not kind and suffix in VIDEO_SUFFIXES):
        return "clip"
    if kind == "photo" or (not kind and suffix in IMAGE_SUFFIXES):
        return "photo"
    return "file"


def _keep_file(source: Path, root: Path) -> str:
    """A copy of a plain file, kept where the gateway keeps its own media (the caller may delete theirs)."""
    if source.is_symlink() or not source.is_file() or source.stat().st_size > FILE_MAX:
        raise Refused("the file is missing, a link, or larger than 10 MB")
    root.mkdir(parents=True, exist_ok=True)
    dest = root / (uuid.uuid4().hex + source.suffix.lower())
    shutil.copyfile(source, dest)
    return str(dest)


def _owner_chat(manager: Any):
    """(target, mode, routing meta) of the owner's own private chat: his Telegram chat with the bot,
    else his iMessage chat. Nothing else is ever returned."""
    from . import ownerroute
    chats = ownerroute.targets(manager)
    for mode in ("telegram", "imessage"):
        if mode in chats:
            target, meta = chats[mode]
            return target, mode, dict(meta)
    raise Refused("there is no private chat with the owner to send to")


async def send(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Send one proof to the owner's private chat through manager.send, so the Outbox keeps it with its
    caption and `about`. Raises Refused for anything it will not do."""
    if not isinstance(payload, dict):
        raise Refused("the request must be a JSON object")
    for key in ("to", "target", "chat", "chat_id", "destination", "recipient"):
        if key in payload and str(payload.get(key) or "").strip().lower() not in ("", OWNER):
            raise Refused("this route sends only to the owner's own private chat")
    raw = str(payload.get("path") or "").strip()
    if not raw or not os.path.isabs(raw):
        raise Refused("give the file's absolute path")
    source = Path(raw)
    if not source.exists():
        raise Refused("the file does not exist")
    kind = kind_for(source, str(payload.get("kind") or ""))
    caption = str(payload.get("caption") or "").strip()
    about = " ".join(str(payload.get("about") or "").split())
    from . import imagetool, proof, proofreview
    from .manager import OWNER_THREAD
    try:
        tick = proofreview.target_of(payload)
    except proofreview.Refused as exc:
        raise Refused(str(exc)) from exc
    if tick is not None and kind not in ("photo", "clip"):
        raise Refused("a tick target goes with a photo or a clip")
    root = imagetool.GENERATED_DIR / "proof"
    try:
        if kind == "photo":
            kept = proof.keep(str(source), root)
        elif kind == "clip":
            kept = proof.keep(str(source), root, video=True)
        else:
            kept = _keep_file(source.resolve(strict=True), root)
    except Refused:
        raise
    except Exception as exc:  # noqa: BLE001 -- a bad file is the caller's to fix
        raise Refused(f"the file could not be used as a {kind} ({exc})") from exc
    target, mode, meta = _owner_chat(manager)
    if tick is not None and mode != "telegram":
        raise Refused("Approve and Disapprove need the owner's Telegram chat with the bot")
    # Every photo or clip carries Approve / Disapprove (Telegram only), with or without a tick target.
    review = tick is not None or (kind in ("photo", "clip") and mode == "telegram")
    meta.update({
        {"photo": "generated_images", "clip": "generated_videos", "file": "generated_files"}[kind]: [kept],
        "photo_caption": True, "_build_proof": True, "_reply_shaped": True, "_prepared_exact": True,
        "proof_about": about, "proof_source": "local", "proof_kind": kind,
    })
    token = ""
    if review:
        token = proofreview.new_item(manager.store, tick or {}, caption=caption, about=about, kind=kind,
                                     chat=str(meta.get("telegram_chat_id") or target.removeprefix("tg:")))
        meta.update({"telegram_buttons": proofreview.buttons(token, {"status": "open"}), "photo_buttons": True,
                     "proof_tick": token})
    try:
        result = await manager.send(target, caption, mode, meta, chat_id=OWNER_THREAD, kind="reply",
                                    hold_exempt=True)
    except Exception:
        if token:
            proofreview.failed_to_send(manager.store, token)
        raise
    if result is None or (isinstance(result, dict) and result.get("suppressed")):
        if token:
            proofreview.failed_to_send(manager.store, token)
        return {"ok": False, "error": "the gateway did not confirm the send"}
    message_id = str((result or {}).get("id") or "") if isinstance(result, dict) else ""
    row = None
    try:
        row = manager.store.sent_outbox_by_provider_id(message_id) if message_id else None
    except Exception:  # noqa: BLE001
        row = None
    short_id = message_id.rsplit(":", 1)[-1] if message_id else None
    if token:
        proofreview.sent(manager.store, token, short_id or "", (row or {}).get("id"))
    out = {"ok": True, "message_id": short_id, "outbox_id": (row or {}).get("id")}
    if token:
        out["buttons"] = ["Approve", "Disapprove"]
    return out


def reviews(manager: Any) -> Dict[str, Any]:
    from . import proofreview
    return {"ok": True, "reviews": proofreview.summary(manager.store)}


def arrived_on(request: Any, path: str) -> bool:
    """Whether a request came in on the local socket itself (and not over TCP, the tunnel included)."""
    transport = getattr(request, "transport", None)
    if transport is None or not path:
        return False
    sock = transport.get_extra_info("sockname")
    return isinstance(sock, str) and sock == path


def app(manager: Any, path: str):
    """The socket's own app: the proof route and the read-back of proof reviews, nothing else."""
    from aiohttp import web

    async def handle(request: "web.Request") -> "web.Response":
        if not arrived_on(request, path):
            raise web.HTTPNotFound()
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"ok": False, "error": "the request must be JSON"}, status=400)
        try:
            out = await send(manager, payload)
        except Refused as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=403)
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).exception("[local-proof] send failed")
            return web.json_response({"ok": False, "error": f"the send failed ({type(exc).__name__})"}, status=500)
        return web.json_response(out, status=200 if out.get("ok") else 502)

    async def handle_reviews(request: "web.Request") -> "web.Response":
        if not arrived_on(request, path):
            raise web.HTTPNotFound()
        return web.json_response(reviews(manager))

    application = web.Application(client_max_size=64 * 1024)
    application.router.add_post(ROUTE, handle)
    application.router.add_post(REVIEWS_ROUTE, handle_reviews)
    return application


async def start(manager: Any) -> Any:
    """Open the socket (mode 600) and serve the route. Returns the runner to clean up, or None."""
    path = socket_path()
    if not path or manager is None or not hasattr(manager, "send"):
        return None
    from aiohttp import web
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    runner = web.AppRunner(app(manager, path))
    await runner.setup()
    old_umask = os.umask(0o077)
    try:
        await web.UnixSite(runner, path).start()
    finally:
        os.umask(old_umask)
    os.chmod(path, 0o600)
    return runner


if __name__ == "__main__":
    sys.exit(main())

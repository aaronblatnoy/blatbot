"""The one-time pages behind a connection link, served by the gateway (public through the tunnel,
like /p/ pages): /c/<token> takes a key or starts a sign-in, /c/oauth/callback finishes one,
/c/logo/<domain> serves a service's logo from a local cache.

A link is 32+ random characters, lives 30 minutes and works once; it is only ever sent to the
verified owner. Nothing typed into the page is logged, echoed, or written anywhere but the
instance env file. Pages carry only the service's logo and name, a field and a button.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any, Dict

from aiohttp import web

from . import connections

logger = logging.getLogger(__name__)

HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'",
}

_CSS = """
:root{color-scheme:dark}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#090d1d;color:#e8ecf7;
font:16px/1.4 -apple-system,BlinkMacSystemFont,"Inter",system-ui,sans-serif}
.card{width:min(360px,calc(100vw - 32px));background:#11172b;border:1px solid #1f2742;border-radius:14px;padding:24px;box-sizing:border-box}
h1{display:flex;align-items:center;gap:12px;margin:0 0 20px;font-size:20px;font-weight:600}
h1 img{width:32px;height:32px;border-radius:7px;background:#fff}
input{width:100%;box-sizing:border-box;padding:12px;border-radius:9px;border:1px solid #2a3456;background:#0b1022;color:#e8ecf7;font:inherit}
button{margin-top:14px;width:100%;padding:12px;border:0;border-radius:9px;background:#5b7cfa;color:#fff;font:inherit;font-weight:600;cursor:pointer}
.mark{width:56px;height:56px;margin:8px auto 0;display:block}
.err{margin:14px 0 0;color:#ff8a8a;font-size:14px}
"""


def _page(title: str, logo: str, body: str, status: int = 200) -> web.Response:
    img = f'<img src="/c/logo/{html.escape(logo)}" alt="">' if logo and connections.LOGO_RE.match(logo) else ""
    doc = (f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
           f"<title>{html.escape(title)}</title><style>{_CSS}</style></head><body><main class=card>"
           f"<h1>{img}{html.escape(title)}</h1>{body}</main></body></html>")
    return web.Response(text=doc, status=status, content_type="text/html", charset="utf-8", headers=HEADERS)


_OK = ('<svg class=mark viewBox="0 0 24 24" fill="none" stroke="#3ecf8e" stroke-width="2" stroke-linecap="round" '
       'stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M7.5 12.5l3 3 6-6.5"/></svg>')
_BAD = ('<svg class=mark viewBox="0 0 24 24" fill="none" stroke="#ff8a8a" stroke-width="2" stroke-linecap="round">'
        '<circle cx="12" cy="12" r="10"/><path d="M15 9l-6 6M9 9l6 6"/></svg>')


def _entry(name: str) -> Dict[str, Any]:
    return connections.load().get(name) or {"name": name, "title": name}


def _not_found() -> web.Response:
    return web.Response(status=404, text="Not found", content_type="text/plain", headers=HEADERS)


def _result_page(e: Dict[str, Any], res: Dict[str, Any]) -> web.Response:
    title, logo = e.get("title") or e.get("name") or "", e.get("logo") or ""
    if res.get("status") == "connected":
        return _page(title, logo, _OK)
    msg = html.escape(str(res.get("message") or ""))
    return _page(title, logo, _BAD + (f'<p class=err>{msg}</p>' if msg else ""), status=400)


async def handle_link(request: web.Request) -> web.StreamResponse:
    token = request.match_info.get("token", "")
    rec = connections.read_link(token)
    if rec is None:
        return _not_found()
    e = _entry(rec["name"])
    if rec.get("kind") == "oauth":
        if not rec.get("auth_url"):
            return _not_found()
        raise web.HTTPFound(rec["auth_url"], headers=HEADERS)
    label = html.escape(e.get("secret_label") or "Key")
    form = (f'<form method=post autocomplete=off><input type=password name=secret aria-label="{label}" '
            f'placeholder="{label}" autofocus required minlength=8 maxlength=512 spellcheck=false>'
            '<button type=submit>Connect</button></form>')
    return _page(e.get("title") or rec["name"], e.get("logo") or "", form)


async def handle_submit(request: web.Request) -> web.StreamResponse:
    token = request.match_info.get("token", "")
    rec = connections.read_link(token)
    if rec is None or rec.get("kind") != "secret":
        return _not_found()
    data = await request.post()
    value = str(data.get("secret") or "").strip()
    if not connections.SECRET_RE.match(value):
        e = _entry(rec["name"])
        return _page(e.get("title") or rec["name"], e.get("logo") or "",
                     _BAD + "<p class=err>No spaces or quotes, 8 to 512 characters.</p>", status=400)
    connections.use_link(token)
    res = await connections.set_secret(rec["name"], value, by_owner=True)
    await _tell_owner(request, rec, res)
    return _result_page(_entry(rec["name"]), res)


async def handle_callback(request: web.Request) -> web.StreamResponse:
    state = request.query.get("state", "")
    code = request.query.get("code", "")
    rec = connections.read_link(state)
    if rec is None:
        return _not_found()
    if not code:
        connections.use_link(state)
        res = {"status": "error", "message": "Sign-in was cancelled."}
    else:
        from . import connoauth
        try:
            res = await connoauth.complete(state, code)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[connections] %s sign-in failed: %s", rec.get("name"), type(exc).__name__)
            res = {"status": "error", "message": "Sign-in failed."}
    await _tell_owner(request, rec, res)
    return _result_page(_entry(rec["name"]), res)


async def handle_logo(request: web.Request) -> web.StreamResponse:
    domain = request.match_info.get("domain", "")
    data = await connections.logo_bytes(domain)
    if not data:
        return _not_found()
    return web.Response(body=data, content_type="image/png", headers={"Cache-Control": "public, max-age=604800"})


async def _tell_owner(request: web.Request, rec: Dict[str, Any], res: Dict[str, Any]) -> None:
    """Close the loop in the chat the connection was asked for in (if any), without the key."""
    hook = request.app.get("connections.notify")
    if hook is None:
        return
    try:
        await hook(rec, res)
    except Exception:  # noqa: BLE001
        logger.warning("[connections] could not report %s back to the chat", rec.get("name"))


def register(app: web.Application) -> None:
    app.router.add_get("/c/oauth/callback", handle_callback)
    app.router.add_get(r"/c/logo/{domain:[A-Za-z0-9.-]{3,80}}", handle_logo)
    app.router.add_get(r"/c/{token:[A-Za-z0-9_-]{32,64}}", handle_link)
    app.router.add_post(r"/c/{token:[A-Za-z0-9_-]{32,64}}", handle_submit)

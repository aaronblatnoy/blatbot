"""Remote (streamable HTTP) MCP servers for the ToolBox.

A server in ~/.claude.json with `"type": "http"` (or a `url` and no `command`) is
reached over streamable HTTP. Its headers come from the entry's `headers` block,
with `${VAR}` / `${VAR:-default}` filled from the environment. When the entry sets
no Authorization header, the bearer token is the OAuth access token Claude Code
keeps for that server in ~/.claude/.credentials.json (`mcpOAuth`), matched by
server name, then by URL. An expired token is refreshed with its refresh token
and written back, so Claude Code on the same machine keeps working with it.

A server stays connected for as long as the gateway runs, far longer than a token lives
(Granola's lasts six hours). So the token is not fixed when the connection opens: every
request carries the token the file holds now (`bearer_auth`), refreshed when it is about to
expire, and a request the server answers with 401 is sent once more with a token refreshed
whatever the file says about its expiry. (2026-12-13: connections opened once kept the
token they started with, so Granola, Linear and Dropbox answered 401 from the hour their
token expired until the gateway was next restarted, 16 hours for Granola.)

No token value is ever logged.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import re
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

HTTP_TYPES = ("http", "streamable-http", "streamable_http", "sse")
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_UA = "inkbox-claude-mcp/1.0"


def is_http(cfg: Dict[str, Any]) -> bool:
    return cfg.get("type") in HTTP_TYPES or (bool(cfg.get("url")) and not cfg.get("command"))


def is_launchable(cfg: Dict[str, Any]) -> bool:
    return bool(cfg) and ((is_http(cfg) and bool(cfg.get("url"))) or (cfg.get("type") in (None, "stdio") and bool(cfg.get("command"))))


def _expand(value: str) -> str:
    return _VAR.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), value)


def credentials_path() -> str:
    return os.getenv("MCP_OAUTH_CREDENTIALS") or os.path.expanduser("~/.claude/.credentials.json")


def _norm(url: str) -> str:
    return (url or "").rstrip("/")


def _find_entry(entries: Dict[str, Any], server: str, url: str) -> Optional[str]:
    """Key of the stored OAuth entry for this server: same server name first, then same URL.
    Among several, the one that expires last."""
    def best(keys: list) -> Optional[str]:
        keys = [k for k in keys if (entries[k] or {}).get("accessToken")]
        return max(keys, key=lambda k: entries[k].get("expiresAt") or 0) if keys else None
    by_name = [k for k, v in entries.items() if (v or {}).get("serverName") == server or k.split("|")[0] == server]
    return best(by_name) or best([k for k, v in entries.items() if _norm((v or {}).get("serverUrl")) == _norm(url)])


def _token_endpoint(entry: Dict[str, Any]) -> Optional[str]:
    ds = entry.get("discoveryState") or {}
    urls = [ds.get("authServerMetadataUrl")]
    for base in (ds.get("authorizationServerUrl"), entry.get("issuer")):
        if base:
            p = urllib.parse.urlparse(base)
            root = f"{p.scheme}://{p.netloc}"
            path = p.path.rstrip("/")
            urls += [f"{root}/.well-known/oauth-authorization-server{path}",
                     f"{root}/.well-known/oauth-authorization-server",
                     f"{root}/.well-known/openid-configuration"]
    for u in [u for u in urls if u]:
        try:
            req = urllib.request.Request(u, headers={"Accept": "application/json", "User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=15) as r:
                meta = json.loads(r.read().decode())
            if meta.get("token_endpoint"):
                return meta["token_endpoint"]
        except Exception:
            continue
    return None


def _refresh(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    endpoint = _token_endpoint(entry)
    if not endpoint:
        return None
    form = {"grant_type": "refresh_token", "refresh_token": entry["refreshToken"]}
    if entry.get("clientId"):
        form["client_id"] = entry["clientId"]
    if entry.get("clientSecret"):
        form["client_secret"] = entry["clientSecret"]
    req = urllib.request.Request(endpoint, data=urllib.parse.urlencode(form).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded",
                                          "Accept": "application/json", "User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def oauth_token(server: str, url: str, *, now: Optional[float] = None, rejected: Optional[str] = None) -> Optional[str]:
    """The live access token Claude Code stored for this server, refreshed when it has expired.
    `rejected` is a token the server just refused (401): when the file still holds that same
    token it is refreshed now, whatever its recorded expiry says."""
    path = credentials_path()
    if not os.path.exists(path):
        return None
    now = time.time() if now is None else now
    with open(path + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = json.load(open(path))
            entries = data.get("mcpOAuth") or {}
            key = _find_entry(entries, server, url)
            if key is None:
                return None
            entry = entries[key]
            exp = entry.get("expiresAt")
            stale = bool(exp and exp / 1000.0 < now + 60) or (rejected is not None and entry.get("accessToken") == rejected)
            if stale and entry.get("refreshToken"):
                try:
                    got = _refresh(entry)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("mcp oauth: refresh for %s failed: %s", server, type(exc).__name__)
                    got = None
                if got and got.get("access_token"):
                    entry["accessToken"] = got["access_token"]
                    if got.get("refresh_token"):
                        entry["refreshToken"] = got["refresh_token"]
                    if got.get("expires_in"):
                        entry["expiresAt"] = int((now + float(got["expires_in"])) * 1000)
                    tmp = path + ".tmp"
                    with open(tmp, "w") as fh:
                        json.dump(data, fh, indent=2)
                    os.chmod(tmp, 0o600)
                    os.replace(tmp, path)
                    logger.info("mcp oauth: refreshed the token for %s", server)
            return entry.get("accessToken")
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def headers_for(server: str, cfg: Dict[str, Any]) -> Dict[str, str]:
    headers = {str(k): _expand(str(v)) for k, v in (cfg.get("headers") or {}).items()}
    if not any(k.lower() == "authorization" for k in headers):
        token = oauth_token(server, cfg.get("url") or "")
        if token:
            headers["Authorization"] = f"Bearer {token}"
    headers.setdefault("User-Agent", _UA)
    return headers


# ---- the token on every request ------------------------------------------------------------------------------------
TOKEN_RECHECK_S = 30.0       # how long a request may reuse the token last read from the file


class Bearer:
    """The Authorization header of one server's requests, read from the stored sign-in as each
    request is sent. `flow` is an httpx auth flow: it yields the request, and when the answer is
    401 it yields it once more with a refreshed token."""

    def __init__(self, server: str, url: str):
        self.server, self.url = server, url
        self._token: Optional[str] = None
        self._read_at = 0.0

    def current(self) -> Optional[str]:
        if self._token is None or time.monotonic() - self._read_at > TOKEN_RECHECK_S:
            self._token, self._read_at = oauth_token(self.server, self.url), time.monotonic()
        return self._token

    def after_refusal(self, refused: Optional[str]) -> Optional[str]:
        self._token, self._read_at = oauth_token(self.server, self.url, rejected=refused), time.monotonic()
        return self._token

    async def flow(self, request: Any):
        token = await asyncio.to_thread(self.current)
        if token:
            request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        if getattr(response, "status_code", 0) != 401:
            return
        try:
            fresh = await asyncio.to_thread(self.after_refusal, token)
        except Exception as exc:  # noqa: BLE001 - the 401 stands; nothing about the token is logged
            logger.warning("mcp oauth: could not refresh for %s after a 401: %s", self.server, type(exc).__name__)
            return
        if fresh and fresh != token:
            logger.info("mcp oauth: %s refused its token; sent again with a refreshed one", self.server)
            request.headers["Authorization"] = f"Bearer {fresh}"
            yield request


def bearer_auth(server: str, cfg: Dict[str, Any]) -> Any:
    """An httpx auth object that puts the stored token on every request (see Bearer), or None when
    the entry sets its own Authorization header or no sign-in is stored for the server."""
    if any(str(k).lower() == "authorization" for k in (cfg.get("headers") or {})):
        return None
    url = cfg.get("url") or ""
    try:
        if not os.path.exists(credentials_path()):
            return None
        entries = (json.load(open(credentials_path())).get("mcpOAuth") or {})
        if _find_entry(entries, server, url) is None:
            return None
    except Exception:  # noqa: BLE001
        return None
    try:
        from mcp.shared import _httpx_utils as utils
        lib = getattr(utils, "httpx2", None) or getattr(utils, "httpx")
    except Exception:  # noqa: BLE001
        return None
    bearer = Bearer(server, url)

    class _Auth(lib.Auth):  # type: ignore[name-defined,misc]
        def async_auth_flow(self, request: Any):
            return bearer.flow(request)

    return _Auth()

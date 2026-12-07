"""Remote (streamable HTTP) MCP servers for the ToolBox.

A server in ~/.claude.json with `"type": "http"` (or a `url` and no `command`) is
reached over streamable HTTP. Its headers come from the entry's `headers` block,
with `${VAR}` / `${VAR:-default}` filled from the environment. When the entry sets
no Authorization header, the bearer token is the OAuth access token Claude Code
keeps for that server in ~/.claude/.credentials.json (`mcpOAuth`), matched by
server name, then by URL. An expired token is refreshed with its refresh token
and written back, so Claude Code on the same machine keeps working with it.

No token value is ever logged.
"""
from __future__ import annotations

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


def oauth_token(server: str, url: str, *, now: Optional[float] = None) -> Optional[str]:
    """The live access token Claude Code stored for this server, refreshed when it has expired."""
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
            if exp and exp / 1000.0 < now + 60 and entry.get("refreshToken"):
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

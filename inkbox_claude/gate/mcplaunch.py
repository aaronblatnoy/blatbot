"""Start one added connection as a stdio MCP server: `python -m inkbox_claude.gate.mcplaunch <name>`.

A run's MCP config names this module, never the server's own command, so no secret is ever in
a run's config, its command line or a log: the secret is read here, from the instance env file
(or the OAuth token file), at launch.

  command connection: exec the command with the secret in its environment variable.
  URL connection:     relay stdio JSON-RPC to the streamable-HTTP endpoint, keeping the
                      Mcp-Session-Id the server hands out, with the bearer secret or an OAuth
                      access token (refreshed here when it is about to expire).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

USER_AGENT = "inkbox-claude-connection/1.0"


def _entry(name: str) -> Dict[str, Any]:
    from . import connections
    e = connections.load().get(name)
    if not e:
        raise SystemExit(f"no connection named {name}")
    return e


def _exec_command(e: Dict[str, Any]) -> None:
    from . import connections
    env = dict(os.environ)
    for k in ("CONNECTIONS_HOME", "CONNECTIONS_ENV_FILE"):
        env.pop(k, None)
    if e.get("secret_env"):
        env[e["secret_env"]] = connections.read_secret(e["name"])
    cmd = [e["command"]] + list(e.get("args") or [])
    os.execvpe(cmd[0], cmd, env)


# ---------------------------------------------------------------------------
# OAuth access token, refreshed when near expiry (the token file is the connection's own)
# ---------------------------------------------------------------------------

_tok_lock = threading.Lock()


def _post_form(url: str, data: Dict[str, str]) -> Dict[str, Any]:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode() or "{}")


def oauth_token(name: str, force: bool = False) -> str:
    from . import connections
    path = connections.oauth_path(name)
    with _tok_lock:
        try:
            tok = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return ""
        if (force or float(tok.get("expires_at") or 0) - time.time() < 120) and tok.get("refresh_token"):
            data = {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": tok["client_id"]}
            if tok.get("client_secret"):
                data["client_secret"] = tok["client_secret"]
            if tok.get("resource"):
                data["resource"] = tok["resource"]
            try:
                fresh = _post_form(tok["token_endpoint"], data)
            except Exception:  # noqa: BLE001 - an expired sign-in shows up as a 401 below
                fresh = {}
            if fresh.get("access_token"):
                tok["access_token"] = fresh["access_token"]
                if fresh.get("refresh_token"):
                    tok["refresh_token"] = fresh["refresh_token"]
                tok["expires_at"] = time.time() + float(fresh.get("expires_in") or 3600)
                connections._write_private(path, json.dumps(tok))
        return str(tok.get("access_token") or "")


# ---------------------------------------------------------------------------
# stdio <-> streamable HTTP relay
# ---------------------------------------------------------------------------


class Relay:
    def __init__(self, e: Dict[str, Any]):
        self.e = e
        self.url = e["url"]
        self.session_id = ""
        self.protocol = ""
        self.out_lock = threading.Lock()

    def _auth_headers(self, force_refresh: bool = False) -> Dict[str, str]:
        from . import connections
        e = self.e
        if e.get("auth") == "oauth":
            tok = oauth_token(e["name"], force=force_refresh)
            return {"Authorization": f"Bearer {tok}"} if tok else {}
        if e.get("auth") == "secret":
            secret = connections.read_secret(e["name"])
            if not secret:
                return {}
            header = e.get("header") or "Authorization"
            value = f"Bearer {secret}" if e.get("bearer", True) and header.lower() == "authorization" else secret
            return {header: value}
        return {}

    def _post(self, msg: Dict[str, Any], retry: bool = True) -> List[Dict[str, Any]]:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "User-Agent": USER_AGENT}
        headers.update(self._auth_headers())
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol:
            headers["MCP-Protocol-Version"] = self.protocol
        req = urllib.request.Request(self.url, data=json.dumps(msg).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                sid = r.headers.get("Mcp-Session-Id")
                if sid:
                    self.session_id = sid
                ctype = r.headers.get("Content-Type", "")
                body = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as err:
            if err.code == 401 and retry and self.e.get("auth") == "oauth":
                self._auth_headers(force_refresh=True)
                return self._post(msg, retry=False)
            if err.code == 404 and retry and self.session_id and msg.get("method") != "initialize":
                self.session_id = ""   # the server dropped the session; a fresh one is opened on demand
            text = "sign-in expired or the key was refused" if err.code in (401, 403) else f"HTTP {err.code}"
            return [{"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32000, "message": text}}] if "id" in msg else []
        except Exception as exc:  # noqa: BLE001
            return [{"jsonrpc": "2.0", "id": msg.get("id"),
                     "error": {"code": -32000, "message": f"{type(exc).__name__}"}}] if "id" in msg else []
        if not body.strip():
            return []
        if "text/event-stream" in ctype:
            out = []
            for chunk in body.replace("\r\n", "\n").split("\n\n"):
                data = "\n".join(l[5:].lstrip() for l in chunk.split("\n") if l.startswith("data:"))
                if data.strip():
                    try:
                        out.append(json.loads(data))
                    except ValueError:
                        continue
            return out
        parsed = json.loads(body)
        return parsed if isinstance(parsed, list) else [parsed]

    def _emit(self, msgs: List[Dict[str, Any]]) -> None:
        with self.out_lock:
            for m in msgs:
                sys.stdout.write(json.dumps(m) + "\n")
            sys.stdout.flush()

    def handle(self, msg: Dict[str, Any]) -> None:
        replies = self._post(msg)
        if msg.get("method") == "initialize":
            for r in replies:
                pv = ((r.get("result") or {}).get("protocolVersion")) if isinstance(r, dict) else None
                if pv:
                    self.protocol = str(pv)
        self._emit(replies)

    def run(self) -> None:
        pool = ThreadPoolExecutor(max_workers=4)
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            # initialize and notifications go in order; calls may overlap
            if msg.get("method") == "initialize" or "id" not in msg:
                self.handle(msg)
            else:
                pool.submit(self.handle, msg)
        pool.shutdown(wait=True)


def main(argv: Optional[List[str]] = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        raise SystemExit("usage: python -m inkbox_claude.gate.mcplaunch <name>")
    e = _entry(argv[0])
    if e.get("url"):
        Relay(e).run()
    else:
        _exec_command(e)


if __name__ == "__main__":
    main()

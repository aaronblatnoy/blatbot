"""Sign-in (OAuth 2.1 with PKCE) for a hosted MCP server, the way MCP clients do it:

  1. discover: the server's protected-resource metadata names its authorization server
     (RFC 9728, from the 401's WWW-Authenticate or /.well-known/oauth-protected-resource),
     whose metadata (RFC 8414) gives the authorize, token and registration endpoints;
  2. register this assistant as a client (dynamic client registration, RFC 7591);
  3. hand the owner a one-time link that redirects to the authorize URL (PKCE S256, state);
  4. the provider redirects back to /c/oauth/callback; the code is exchanged for tokens,
     which are kept in connections/oauth/<name>.json (0600). mcplaunch refreshes them.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import secrets
import time
import urllib.parse
from typing import Any, Dict, Optional, Tuple

import httpx

from . import connections

logger = logging.getLogger(__name__)
_UA = {"User-Agent": "inkbox-claude-connection/1.0", "Accept": "application/json"}


def _origin(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    return f"{p.scheme}://{p.netloc}"


def _well_known(base: str, suffix: str) -> list:
    """RFC 8414 / 9728 locations: path-inserted first, then the root."""
    p = urllib.parse.urlsplit(base)
    path = p.path.rstrip("/")
    out = []
    if path:
        out.append(f"{p.scheme}://{p.netloc}/.well-known/{suffix}{path}")
    out.append(f"{p.scheme}://{p.netloc}/.well-known/{suffix}")
    return out


async def discover(client: httpx.AsyncClient, url: str) -> Dict[str, Any]:
    prm_url = ""
    scopes = None
    try:
        r = await client.post(url, json={"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "blatbot", "version": "1"}}},
            headers={**_UA, "Accept": "application/json, text/event-stream"})
        m = re.search(r'resource_metadata="([^"]+)"', r.headers.get("www-authenticate", ""))
        if m:
            prm_url = m.group(1)
        sm = re.search(r'scope="([^"]+)"', r.headers.get("www-authenticate", ""))
        if sm:
            scopes = sm.group(1)
    except httpx.HTTPError:
        pass
    issuer = ""
    resource = url
    for cand in ([prm_url] if prm_url else []) + _well_known(url, "oauth-protected-resource"):
        try:
            r = await client.get(cand, headers=_UA)
            if r.status_code == 200:
                prm = r.json()
                issuer = (prm.get("authorization_servers") or [""])[0]
                resource = prm.get("resource") or url
                if not scopes and prm.get("scopes_supported"):
                    scopes = " ".join(prm["scopes_supported"])
                break
        except (httpx.HTTPError, ValueError):
            continue
    issuer = issuer or _origin(url)
    meta: Dict[str, Any] = {}
    for cand in _well_known(issuer, "oauth-authorization-server") + _well_known(issuer, "openid-configuration"):
        try:
            r = await client.get(cand, headers=_UA)
            if r.status_code == 200 and r.json().get("authorization_endpoint"):
                meta = r.json()
                break
        except (httpx.HTTPError, ValueError):
            continue
    if not meta:
        raise RuntimeError("the service does not publish sign-in details")
    return {"meta": meta, "resource": resource, "scope": scopes}


def _pkce() -> Tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


async def start(e: Dict[str, Any], client: Optional[httpx.AsyncClient] = None,
                extra: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    """Prepare a sign-in for the entry; returns (authorize URL, one-time link token)."""
    redirect = connections.oauth_redirect_uri()
    if not redirect:
        raise RuntimeError("this instance has no public address for a sign-in to come back to")
    own = client is None
    client = client or httpx.AsyncClient(timeout=20, follow_redirects=True)
    try:
        d = await discover(client, e["url"])
        meta = d["meta"]
        reg = meta.get("registration_endpoint")
        if not reg:
            raise RuntimeError("the service does not let new apps register for sign-in")
        r = await client.post(reg, json={"client_name": "Blatbot", "redirect_uris": [redirect],
                                         "grant_types": ["authorization_code", "refresh_token"],
                                         "response_types": ["code"], "token_endpoint_auth_method": "none"},
                              headers=_UA)
        if r.status_code >= 300:
            raise RuntimeError(f"registration refused (HTTP {r.status_code})")
        cl = r.json()
    finally:
        if own:
            await client.aclose()
    verifier, challenge = _pkce()
    token = connections.new_link(e["name"], "oauth", {
        "client_id": cl["client_id"], "client_secret": cl.get("client_secret") or "",
        "token_endpoint": meta["token_endpoint"], "verifier": verifier, "resource": d["resource"],
        "redirect_uri": redirect, **(extra or {})})
    q = {"response_type": "code", "client_id": cl["client_id"], "redirect_uri": redirect,
         "code_challenge": challenge, "code_challenge_method": "S256", "state": token, "resource": d["resource"]}
    if d.get("scope"):
        q["scope"] = d["scope"]
    auth_url = meta["authorization_endpoint"] + ("&" if "?" in meta["authorization_endpoint"] else "?") + urllib.parse.urlencode(q)
    rec = connections.read_link(token) or {}
    rec["auth_url"] = auth_url
    connections.update_link(token, rec)
    return auth_url, token


async def complete(state: str, code: str, client: Optional[httpx.AsyncClient] = None) -> Dict[str, Any]:
    """The provider came back: exchange the code, keep the tokens, resolve the tools."""
    rec = connections.use_link(state)
    if not rec or rec.get("kind") != "oauth":
        return {"status": "error", "message": "This sign-in link has expired."}
    own = client is None
    client = client or httpx.AsyncClient(timeout=20)
    try:
        data = {"grant_type": "authorization_code", "code": code, "redirect_uri": rec["redirect_uri"],
                "client_id": rec["client_id"], "code_verifier": rec["verifier"], "resource": rec["resource"]}
        if rec.get("client_secret"):
            data["client_secret"] = rec["client_secret"]
        r = await client.post(rec["token_endpoint"], data=data, headers=_UA)
        if r.status_code >= 300:
            return {"status": "error", "name": rec["name"], "message": f"Sign-in was refused (HTTP {r.status_code})."}
        tok = r.json()
    finally:
        if own:
            await client.aclose()
    if not tok.get("access_token"):
        return {"status": "error", "name": rec["name"], "message": "Sign-in returned no token."}
    from .. import logredact
    logredact.add_secret(tok["access_token"])
    if tok.get("refresh_token"):
        logredact.add_secret(tok["refresh_token"])
    connections._write_private(connections.oauth_path(rec["name"]), json.dumps({
        "access_token": tok["access_token"], "refresh_token": tok.get("refresh_token") or "",
        "expires_at": time.time() + float(tok.get("expires_in") or 3600), "client_id": rec["client_id"],
        "client_secret": rec.get("client_secret") or "", "token_endpoint": rec["token_endpoint"],
        "resource": rec["resource"]}))
    return await connections.finish(rec["name"])

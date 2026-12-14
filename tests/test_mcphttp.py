import json
import os

from inkbox_claude.gate import mcphttp


def _write(tmp_path, entries):
    p = tmp_path / "creds.json"
    p.write_text(json.dumps({"claudeAiOauth": {"x": 1}, "mcpOAuth": entries}))
    return str(p)


def test_http_detection():
    assert mcphttp.is_http({"type": "http", "url": "https://x/mcp"})
    assert mcphttp.is_http({"url": "https://x/mcp"})
    assert not mcphttp.is_http({"command": "node", "args": []})
    assert mcphttp.is_launchable({"command": "node"})
    assert mcphttp.is_launchable({"type": "http", "url": "https://x"})
    assert not mcphttp.is_launchable({"type": "http"})
    assert not mcphttp.is_launchable({})


def test_headers_expand_env_and_keep_explicit_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("MCP_OAUTH_CREDENTIALS", _write(tmp_path, {}))
    monkeypatch.setenv("SOME_KEY", "abc")
    h = mcphttp.headers_for("svc", {"url": "https://x", "headers": {"Authorization": "Bearer ${SOME_KEY}",
                                                                  "X-Other": "${MISSING:-dflt}"}})
    assert h["Authorization"] == "Bearer abc" and h["X-Other"] == "dflt"


def test_oauth_token_by_name_then_url(monkeypatch, tmp_path):
    path = _write(tmp_path, {
        "granola|1": {"serverName": "granola", "serverUrl": "https://g/mcp", "accessToken": "tokA"},
        "plugin:apollo:apollo|2": {"serverName": "plugin:apollo:apollo", "serverUrl": "https://a/mcp/",
                                   "accessToken": "tokB"},
    })
    monkeypatch.setenv("MCP_OAUTH_CREDENTIALS", path)
    assert mcphttp.headers_for("granola", {"url": "https://other"})["Authorization"] == "Bearer tokA"
    assert mcphttp.headers_for("apollo", {"url": "https://a/mcp"})["Authorization"] == "Bearer tokB"
    assert "Authorization" not in mcphttp.headers_for("nobody", {"url": "https://none"})


def test_expired_token_is_refreshed_and_saved(monkeypatch, tmp_path):
    path = _write(tmp_path, {"svc|1": {"serverName": "svc", "serverUrl": "https://s", "accessToken": "old",
                                       "refreshToken": "r1", "expiresAt": 1000, "clientId": "c"}})
    monkeypatch.setenv("MCP_OAUTH_CREDENTIALS", path)
    seen = {}

    def fake_refresh(entry):
        seen["rt"] = entry["refreshToken"]
        return {"access_token": "new", "refresh_token": "r2", "expires_in": 3600}

    monkeypatch.setattr(mcphttp, "_refresh", fake_refresh)
    assert mcphttp.oauth_token("svc", "https://s", now=2000.0) == "new"
    saved = json.load(open(path))
    e = saved["mcpOAuth"]["svc|1"]
    assert seen["rt"] == "r1" and e["refreshToken"] == "r2" and e["expiresAt"] == int((2000 + 3600) * 1000)
    assert saved["claudeAiOauth"] == {"x": 1}
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"


def test_failed_refresh_keeps_old_token(monkeypatch, tmp_path):
    path = _write(tmp_path, {"svc|1": {"serverName": "svc", "accessToken": "old", "refreshToken": "r1",
                                       "expiresAt": 1000}})
    monkeypatch.setenv("MCP_OAUTH_CREDENTIALS", path)

    def boom(entry):
        raise OSError("down")

    monkeypatch.setattr(mcphttp, "_refresh", boom)
    assert mcphttp.oauth_token("svc", "", now=2000.0) == "old"

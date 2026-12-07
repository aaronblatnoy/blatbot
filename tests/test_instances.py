"""instances.py: creating, listing and removing a gateway instance from one name."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

from inkbox_claude import instances, profile


@pytest.fixture()
def root(tmp_path, monkeypatch):
    home = tmp_path / "acct"
    home.mkdir()
    (home / "blatbot").mkdir()
    (home / "blatbot" / ".env").write_text("CLAUDE_CODE_OAUTH_TOKEN=x\nCONSOLE_ALLOWED_ORIGINS=http://100.1.2.3:8793\n"
                                           "GATE_APPROVER_TELEGRAM_ID=12345\n")
    monkeypatch.setenv("BLATBOT_INSTANCES_ROOT", str(home))
    monkeypatch.setenv("BLATBOT_INSTANCES_DIR", str(home / ".config" / "blatbot-instances"))
    monkeypatch.setenv("BLATBOT_UNIT_DIR", str(home / ".config" / "systemd" / "user"))
    for k in ("CONSOLE_ALLOWED_ORIGINS", "GATE_APPROVER_TELEGRAM_ID", "OWNER_NAME"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(instances, "_port_free", lambda p: True)
    monkeypatch.setattr(instances, "health", lambda port, timeout=2.0: True)
    instances._AUTH_CACHE.clear()
    return home


class FakeSystemd:
    def __init__(self, fail_enable: bool = False):
        self.calls = []
        self.active = set()
        self.fail_enable = fail_enable

    def __call__(self, args):
        self.calls.append(list(args))
        verb = args[2] if len(args) > 2 else ""
        out, rc = "", 0
        if verb == "enable":
            if self.fail_enable:
                return subprocess.CompletedProcess(args, 1, "", "unit failed")
            self.active.add(args[-1])
        elif verb == "disable":
            self.active.discard(args[-1])
        elif verb == "is-active":
            out = "active" if args[-1] in self.active else "inactive"
            rc = 0 if out == "active" else 3
        return subprocess.CompletedProcess(args, rc, out + "\n", "")


def test_slugs_and_names():
    assert instances.slugify("Ops Helper!") == "ops-helper"
    with pytest.raises(instances.InstanceError):
        instances.validate("x")
    with pytest.raises(instances.InstanceError):
        instances.validate("Blatbot")
    with pytest.raises(instances.InstanceError):
        instances.validate("Gondroid")


def test_create_makes_everything_from_one_name(root):
    sd = FakeSystemd()
    row = instances.create("Ops Helper", runner=sd, wait_s=1)
    folder = root / "ops-helper"
    assert row["slug"] == "ops-helper" and row["unit"] == "blatbot-ops-helper"
    assert row["port"] in instances.PORTS and row["port"] != 8793
    assert row["healthy"] and row["unit_state"] == "active"
    assert row["signed_in"] is False and row["state"] == "needs_login"
    assert row["login_command"].endswith("instance login ops-helper") and row["login_command"].startswith("ssh -t ")
    # Own folder, own database path, own env file (600) with fresh secrets only.
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    env_file = folder / ".env"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    names = [k for k, _ in profile.parse_env_file(str(env_file))]
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in names and "TELEGRAM_WEBHOOK_SECRET" in names
    assert "GATE_APPROVER_TELEGRAM_ID" in names   # owner defaults to Blatbot's owner
    assert (folder / "home" / ".claude.json").read_text().strip() == '{"mcpServers": {}}'
    assert "connections_manage" in (folder / "scopes.yaml").read_text()
    # The profile is a real profile, and it points everything at the instance's own folder.
    prof = profile.read(str(root / ".config" / "blatbot-instances" / "ops-helper.yaml"))
    env = prof["env"]
    assert env["GATE_DB_PATH"] == f"{folder}/gate.db" and env["INKBOX_BRIDGE_PORT"] == str(row["port"])
    assert env["GATE_SCOPES_FILE"] == f"{folder}/scopes.yaml" and env["INKBOX_OFFLINE"] == "1"
    assert env["CLAUDE_SESSIONS_ENABLED"] == "0" and env["ACCOUNT_LEDGER"] == "0" and "GRAPHITI_URL" not in env
    assert env["CONSOLE_ALLOWED_ORIGINS"] == "http://100.1.2.3:8793"
    # Its own unit, part of blatbot's, started and enabled.
    unit = (root / ".config" / "systemd" / "user" / "blatbot-ops-helper.service").read_text()
    assert "PartOf=blatbot.service" in unit and f"HOME={folder}/home" in unit  and unit.split("ExecStart=")[1].split("\n")[0].endswith("inkbox-claude run")
    assert ["systemctl", "--user", "enable", "--now", "blatbot-ops-helper"] in sd.calls
    # Listed beside the built-ins, and a second one gets another port.
    assert [i["slug"] for i in instances.everyone()] == ["blatbot", "gondroid", "ops-helper"]
    row2 = instances.create("Second", runner=sd, wait_s=1)
    assert row2["port"] != row["port"]
    with pytest.raises(instances.InstanceError):
        instances.create("Ops Helper", runner=sd, wait_s=1)


def test_other_owner_gets_no_telegram_id(root):
    instances.create("Theirs", owner="Someone Else", runner=FakeSystemd(), wait_s=1)
    names = [k for k, _ in profile.parse_env_file(str(root / "theirs" / ".env"))]
    assert "GATE_APPROVER_TELEGRAM_ID" not in names


def test_failed_start_rolls_back(root):
    with pytest.raises(instances.InstanceError):
        instances.create("Broken", runner=FakeSystemd(fail_enable=True), wait_s=1)
    assert not (root / "broken").exists()
    assert not (root / ".config" / "blatbot-instances" / "broken.yaml").exists()
    assert not (root / ".config" / "systemd" / "user" / "blatbot-broken.service").exists()


def test_remove_deletes_only_what_it_made(root):
    sd = FakeSystemd()
    instances.create("Throwaway", runner=sd, wait_s=1)
    with pytest.raises(instances.InstanceError):
        instances.remove("blatbot", runner=sd)
    with pytest.raises(instances.InstanceError):
        instances.remove("gondroid", runner=sd)
    instances.remove("throwaway", runner=sd)
    assert not (root / "throwaway").exists()
    assert not (root / ".config" / "systemd" / "user" / "blatbot-throwaway.service").exists()
    assert "blatbot-throwaway" not in sd.active
    assert [i["slug"] for i in instances.everyone()] == ["blatbot", "gondroid"]
    assert (root / "blatbot" / ".env").exists()


def test_folder_without_marker_is_never_deleted(root):
    sd = FakeSystemd()
    instances.create("Kept", runner=sd, wait_s=1)
    (root / "kept" / instances.MARKER).unlink()
    with pytest.raises(instances.InstanceError):
        instances.remove("kept", runner=sd)
    assert (root / "kept").exists()


def test_signed_in_reads_the_instance_home(root, monkeypatch):
    sd = FakeSystemd()
    instances.create("Signer", runner=sd, wait_s=1)
    inst = instances.find("signer")
    assert instances.signed_in(inst) is False
    creds = root / "signer" / "home" / ".claude" / ".credentials.json"
    creds.parent.mkdir(parents=True)
    creds.write_text("{}")
    seen = {}

    def fake(args):
        seen["args"] = args
        return subprocess.CompletedProcess(args, 0, '{"loggedIn": true}', "")
    instances._AUTH_CACHE.clear()
    assert instances.signed_in(inst, runner=fake) is True
    assert seen["args"][1:] == ["auth", "status", "--json"]
    env = instances._clean_env(root / "signer" / "home")
    assert env["HOME"].endswith("signer/home") and "CLAUDE_CODE_OAUTH_TOKEN" not in env


def test_console_routes(root, monkeypatch):
    import asyncio
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from inkbox_claude.console import routes, access

    monkeypatch.setattr(access, "is_tailnet_peer", lambda remote: True)
    monkeypatch.setattr(instances, "_run", FakeSystemd())
    sd = FakeSystemd()
    real_create, real_remove = instances.create, instances.remove
    monkeypatch.setattr(instances, "create", lambda name, owner="": real_create(name, owner, runner=sd, wait_s=1))
    monkeypatch.setattr(instances, "remove", lambda slug: real_remove(slug, runner=sd))
    monkeypatch.setattr(instances, "listing", lambda runner=None: [instances.status(i, sd) for i in instances.everyone()])

    async def go():
        app = web.Application()
        routes.register(app, type("G", (), {})())
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            r = await client.get("/console/api/instances")
            data = await r.json()
            assert [i["slug"] for i in data["instances"]] == ["blatbot", "gondroid"]
            assert data["instances"][0]["api_base"].endswith(":8771/console/api")
            r = await client.post("/console/api/instances/create", json={"name": "Web Made"})
            assert r.status == 403   # no origin: cross-origin mutation rejected
            host = f"http://{client.host}:{client.port}"
            r = await client.post("/console/api/instances/create", json={"name": "Web Made"}, headers={"Origin": host})
            data = await r.json()
            assert r.status == 200, data
            assert data["created"]["slug"] == "web-made"
            # The command is a value to copy: its full path survives (no display shortening).
            assert data["created"]["login_command"] == instances.login_command("web-made")
            assert "/bin/inkbox-claude instance login web-made" in data["created"]["login_command"]
            r = await client.post("/console/api/instances/create", json={"name": "Web Made"}, headers={"Origin": host})
            assert r.status == 400
            r = await client.post("/console/api/instances/remove", json={"slug": "web-made"}, headers={"Origin": host})
            assert r.status == 200
            assert [i["slug"] for i in (await r.json())["instances"]] == ["blatbot", "gondroid"]
        finally:
            await client.close()
    asyncio.run(go())

"""instances.py: creating, listing and removing a gateway instance from one name."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

from inkbox_claude import instances, profile

ROOT_APP = Path(__file__).resolve().parent.parent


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
        instances.validate("Sidekick")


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
    assert [i["slug"] for i in instances.everyone()] == ["blatbot", "sidekick", "ops-helper"]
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
        instances.remove("sidekick", runner=sd)
    instances.remove("throwaway", runner=sd)
    assert not (root / "throwaway").exists()
    assert not (root / ".config" / "systemd" / "user" / "blatbot-throwaway.service").exists()
    assert "blatbot-throwaway" not in sd.active
    assert [i["slug"] for i in instances.everyone()] == ["blatbot", "sidekick"]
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
    monkeypatch.setattr(instances, "create", lambda name, owner="", **kw: real_create(name, owner, runner=sd, wait_s=1, **kw))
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
            assert [i["slug"] for i in data["instances"]] == ["blatbot", "sidekick"]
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
            assert [i["slug"] for i in (await r.json())["instances"]] == ["blatbot", "sidekick"]
        finally:
            await client.close()
    asyncio.run(go())


# -- memory: every created bot has its own, chosen at creation and changeable later ---------------

def _env(root, slug):
    return profile.read(str(root / ".config" / "blatbot-instances" / f"{slug}.yaml"))["env"]


def test_default_memory_is_its_own_local_store(root):
    row = instances.create("Mem Default", runner=FakeSystemd(), wait_s=1)
    env = _env(root, "mem-default")
    assert row["memory"] == "local" and env["MEMORY_BACKEND"] == "local"
    assert env["MEMORY_LOCAL_PATH"] == f"{root}/mem-default/memory.db"
    assert env["BLATBOT_CREATED_INSTANCE"] == "1" and "GRAPHITI_GROUP" not in env
    names = [k for k, _ in profile.parse_env_file(str(root / "mem-default" / ".env"))]
    assert "GRAPHITI_URL" not in names
    assert "long_term_memory" in (root / "mem-default" / "scopes.yaml").read_text()


def test_graph_memory_is_its_own_group_never_blatbots(root, monkeypatch):
    monkeypatch.delenv("GRAPHITI_URL", raising=False)
    with pytest.raises(instances.InstanceError):     # no graph service: refused, nothing made
        instances.create("Graphy", memory="graph", runner=FakeSystemd(), wait_s=1)
    assert not (root / "graphy").exists()
    with open(root / "blatbot" / ".env", "a") as fh:
        fh.write("GRAPHITI_URL=http://127.0.0.1:8009\n")
    assert [o for o in instances.options()["memory"] if o["key"] == "graph"][0]["available"]
    instances.create("Graphy", memory="graph", runner=FakeSystemd(), wait_s=1)
    env = _env(root, "graphy")
    assert env["MEMORY_BACKEND"] == "graphiti" and env["GRAPHITI_GROUP"] == "bot_graphy"
    assert "GRAPHITI_URL" not in env   # the address goes in the private env file only
    assert dict(profile.parse_env_file(str(root / "graphy" / ".env")))["GRAPHITI_URL"] == "http://127.0.0.1:8009"


def test_none_and_bad_memory(root):
    instances.create("No Mem", memory="none", runner=FakeSystemd(), wait_s=1)
    assert _env(root, "no-mem")["MEMORY_BACKEND"] == "none"
    with pytest.raises(instances.InstanceError):
        instances.create("Odd Mem", memory="blatbots", runner=FakeSystemd(), wait_s=1)


def test_configure_changes_memory_and_restarts(root):
    with open(root / "blatbot" / ".env", "a") as fh:
        fh.write("GRAPHITI_URL=http://127.0.0.1:8009\n")
    sd = FakeSystemd()
    instances.create("Changer", runner=sd, wait_s=1)
    row = instances.configure("changer", memory="graph", runner=sd, wait_s=1)
    assert row["memory"] == "graph" and ["systemctl", "--user", "restart", "blatbot-changer"] in sd.calls
    env = _env(root, "changer")
    assert env["GRAPHITI_GROUP"] == "bot_changer" and "MEMORY_LOCAL_PATH" not in env
    row = instances.configure("changer", memory="none", runner=sd, wait_s=1)
    assert row["memory"] == "none" and "GRAPHITI_GROUP" not in _env(root, "changer")
    names = [k for k, _ in profile.parse_env_file(str(root / "changer" / ".env"))]
    assert "GRAPHITI_URL" not in names and "INSTANCE_SECRET" in names
    assert stat.S_IMODE((root / "changer" / ".env").stat().st_mode) == 0o600
    assert instances.find("changer")["graph_used"] is True
    with pytest.raises(instances.InstanceError):
        instances.configure("blatbot", machine="sandbox", runner=sd)   # a built-in bot stays where it runs


def test_builtin_bot_settings_are_changed_beside_its_env_and_restart_later(root, monkeypatch):
    monkeypatch.setattr(instances, "app_dir", lambda: ROOT_APP)
    (root / "sidekick").mkdir()
    with open(root / "blatbot" / ".env", "a") as fh:
        fh.write("GRAPHITI_URL=http://127.0.0.1:8009\n")
    sd = FakeSystemd()
    row = instances.configure("blatbot", model="opus", owner="Pat Example", memory="none", runner=sd)
    assert row["restarting"] is True
    env = dict(profile.parse_env_file(str(root / "blatbot" / ".env")))
    assert env["CLAUDE_MODEL"] == "opus" and env["OWNER_NAME"] == "Pat Example" and env["OWNER_FIRST_NAME"] == "Pat"
    assert env["MEMORY_BACKEND"] == "none" and env["CLAUDE_CODE_OAUTH_TOKEN"] == "x"      # other lines untouched
    assert any(c[:3] == ["systemd-run", "--user", "--collect"] and c[-1] == "blatbot" for c in sd.calls)
    assert not any(c[:3] == ["systemctl", "--user", "restart"] for c in sd.calls)         # never from its own process
    blat = instances.find("blatbot")
    assert (blat["model"], blat["owner"], blat["memory"]) == ("opus", "Pat Example", "none")
    # Sidekick keeps its changes in its overrides file, which its profile lists; the profile is untouched.
    row = instances.configure("sidekick", agent="jev", runner=sd)
    over = dict(profile.parse_env_file(str(root / "sidekick" / "overrides.env")))
    assert over["GATE_EXECUTOR"] == "jev" and over["DEEPSEEK_MODEL"] == "deepseek-chat"
    assert instances.find("sidekick")["agent"] == "jev"
    instances.configure("sidekick", memory="local", runner=sd)
    assert instances.find("sidekick")["memory"] == "local"
    instances.configure("sidekick", memory="brain", runner=sd)
    assert instances.find("sidekick")["memory"] == "brain"
    with pytest.raises(instances.InstanceError):
        instances.configure("blatbot", memory="brain", runner=sd)
    with pytest.raises(instances.InstanceError):
        instances.configure("blatbot", model="not-a-model", runner=sd)
    assert instances.configure("blatbot", model="opus", runner=sd).get("restarting") is None   # no change, no restart


def test_owner_of_a_created_bot_is_changed(root):
    sd = FakeSystemd()
    instances.create("Holder", runner=sd, wait_s=1)
    row = instances.configure("holder", owner="Sam Example", runner=sd, wait_s=1)
    assert row["owner"] == "Sam Example"
    assert _env(root, "holder")["OWNER_NAME"] == "Sam Example"
    with pytest.raises(instances.InstanceError):
        instances.configure("holder", owner="x;rm -rf", runner=sd, wait_s=1)


def test_remove_purges_only_a_bot_group(root):
    calls = []

    def runner(args):
        calls.append(list(args))
        return subprocess.CompletedProcess(args, 0, "", "")
    assert instances.purge_graph("blatbot", runner) is False
    assert instances.purge_graph("bot_x; DROP", runner) is False
    assert calls == []


def test_graph_guard_refuses_a_shared_group(monkeypatch):
    from inkbox_claude.gate import graphmem
    monkeypatch.setenv("MEMORY_BACKEND", "graphiti")
    monkeypatch.setenv("GRAPHITI_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("BLATBOT_CREATED_INSTANCE", "1")
    monkeypatch.setattr(graphmem, "SHARED_GROUP", "blatbot")
    assert graphmem.enabled() is False
    monkeypatch.setattr(graphmem, "SHARED_GROUP", "bot_ops")
    assert graphmem.enabled() is True
    monkeypatch.setenv("MEMORY_BACKEND", "none")
    assert graphmem.enabled() is False


def test_local_memory_store_and_privacy(tmp_path, monkeypatch):
    from inkbox_claude.gate import graphmem, localmem
    monkeypatch.setenv("MEMORY_BACKEND", "local")
    monkeypatch.setenv("MEMORY_LOCAL_PATH", str(tmp_path / "memory.db"))
    localmem.reset()
    try:
        assert graphmem.enabled()
        graphmem.record("owner", "inbound", "The quarterly offsite is in Lisbon on March 3", message_id=7)
        graphmem.record("tg:555", "inbound", "My favourite colour is teal", message_id=8, speaker="Dana")
        graphmem.record("owner", "outbound", "Booked the Lisbon hotel", message_id=9)
        assert stat.S_IMODE((tmp_path / "memory.db").stat().st_mode) == 0o600
        owner = graphmem.search("where is the offsite", "owner", True)
        assert any("Lisbon" in f["fact"] for f in owner)
        # Another chat's reader never sees the owner's lines.
        other = graphmem.search("offsite Lisbon", "tg:555", False)
        assert other == []
        mine = graphmem.search("favourite colour", "tg:555", False)
        assert len(mine) == 1 and "teal" in mine[0]["fact"] and mine[0]["fact"].startswith("Dana said")
        assert graphmem.write_now({"group_id": graphmem.SHARED_GROUP, "messages": []}) is False
        assert "Lisbon" in graphmem.render(owner)
    finally:
        localmem.reset()


# -- agent: which agent handles the runs, its model and its own sign-in -------------------------

def test_default_agent_is_claude_code_with_its_own_login(root):
    row = instances.create("Agent Default", runner=FakeSystemd(), wait_s=1)
    env = _env(root, "agent-default")
    assert row["agent"] == "claude_code" and row["model"] == "sonnet" and row["signin"] == "claude"
    assert env["GATE_AGENT"] == "claude_code" and env["GATE_EXECUTOR"] == "claude" and env["CLAUDE_MODEL"] == "sonnet"
    assert env["GATE_FAST_MODEL"] == "sonnet" and "DEEPSEEK_MODEL" not in env
    assert row["login_command"].endswith("instance login agent-default") and row["missing"] == []


def test_jev_agent_needs_its_own_keys(root):
    sd = FakeSystemd()
    row = instances.create("Jevvy", agent="jev", runner=sd, wait_s=1)
    env = _env(root, "jevvy")
    assert env["GATE_EXECUTOR"] == "jev" and env["DEEPSEEK_MODEL"] == "deepseek-chat"
    assert env["GATE_EXECUTOR_FALLBACK"] == "none" and "CLAUDE_MODEL" not in env
    assert row["login_command"] == "" and row["signed_in"] is False
    assert row["missing"] == ["TYPESAFE_API_KEY", "DEEPSEEK_API_KEY"] and row["state"] == "needs_login"
    # Nothing of Blatbot's was copied in.
    names = [k for k, _ in profile.parse_env_file(str(root / "jevvy" / ".env"))]
    assert "TYPESAFE_API_KEY" not in names and "DEEPSEEK_API_KEY" not in names
    instances.set_secret("jevvy", "TYPESAFE_API_KEY", "ts-key-123456", runner=sd, wait_s=1)
    row = instances.set_secret("jevvy", "deepseek_api_key", "ds-key-123456", runner=sd, wait_s=1)
    assert row["signed_in"] is True and row["missing"] == [] and row["state"] == "ready"
    assert stat.S_IMODE((root / "jevvy" / ".env").stat().st_mode) == 0o600
    assert "ds-key-123456" not in str(row)
    with pytest.raises(instances.InstanceError):
        instances.set_secret("jevvy", "PATH", "/tmp/evil-path", runner=sd)
    with pytest.raises(instances.InstanceError):
        instances.set_secret("jevvy", "TYPESAFE_API_KEY", "a\nB=c-long-enough", runner=sd)
    with pytest.raises(instances.InstanceError):
        instances.set_secret("blatbot", "TYPESAFE_API_KEY", "ts-key-123456", runner=sd)


def test_configure_switches_agent_and_model(root):
    sd = FakeSystemd()
    instances.create("Switcher", runner=sd, wait_s=1)
    row = instances.configure("switcher", model="opus", runner=sd, wait_s=1)
    assert row["model"] == "opus" and _env(root, "switcher")["CLAUDE_MODEL"] == "opus"
    row = instances.configure("switcher", agent="jev", runner=sd, wait_s=1)
    env = _env(root, "switcher")
    assert row["agent"] == "jev" and row["model"] == "deepseek-chat"
    assert env["GATE_EXECUTOR"] == "jev" and "CLAUDE_MODEL" not in env and "GATE_FAST_MODEL" not in env
    with pytest.raises(instances.InstanceError):
        instances.configure("switcher", model="opus", runner=sd)   # not a Jev model
    with pytest.raises(instances.InstanceError):
        instances.create("Bad Agent", agent="codex", runner=sd, wait_s=1)


def test_agent_registry_matches_the_gateway_switch(monkeypatch):
    from inkbox_claude import agents
    monkeypatch.delenv("GATE_AGENT", raising=False)
    monkeypatch.setenv("GATE_EXECUTOR", "jev")
    assert agents.running() == "jev"
    monkeypatch.setenv("GATE_EXECUTOR", "claude")
    assert agents.running() == "claude_code"
    assert {o["key"] for o in agents.options()} == {"claude_code", "jev"}


# -- machine: where a bot lives, behind one driver interface ---------------------------------------

class FakeRemote:
    """A machine driver that keeps files in a dict, like a host reached over ssh."""
    remote = True

    def __init__(self):
        self.key, self.machine = "sandbox", {"title": "Sandbox"}
        self.files, self.units, self.active_units, self.calls = {}, {}, set(), []

    def ensure_app(self): self.calls.append("ensure_app"); return "abc"
    def ssh(self, script, input=None, timeout=60):
        import io, tarfile
        if input:
            with tarfile.open(fileobj=io.BytesIO(input), mode="r") as tf:
                for m in tf.getmembers():
                    if m.isfile():
                        self.files[m.name] = (tf.extractfile(m).read().decode(), m.mode)
        return subprocess.CompletedProcess([], 0, "", "")
    def free_port(self, wanted): return wanted[0]
    def root(self): return "/root"
    def app_cli(self): return "/root/.blatbot/app/.venv/bin/inkbox-claude"
    def install(self, spec):
        for rel, (text, mode) in spec["files"].items():
            self.files[rel] = (text, mode)
        self.units[spec["slug"]] = spec["unit"]
        self.active_units.add(spec["slug"])
    def active(self, slug): return "active" if slug in self.active_units else "inactive"
    def restart(self, slug): self.calls.append(("restart", slug)); return subprocess.CompletedProcess([], 0, "", "")
    def stop(self, slug): self.active_units.discard(slug)
    def start(self, slug): self.active_units.add(slug)
    def read_file(self, rel): return self.files[rel][0]
    def write_file(self, rel, text, mode=0o600): self.files[rel] = (text, mode)
    def login_command(self, slug): return f"ssh -t night-owl ssh -t root@sandbox inkbox-claude instance login {slug}"
    def signed_in_probe(self, slug): return False
    def link_socket(self, slug): return f"/root/{slug}/console.sock"
    def link_unit(self, slug, port, graph_port=0, graph_remote_port=0):
        self.links = getattr(self, "links", {})
        self.links[slug] = (graph_port, graph_remote_port)
        return f"[Service]\nExecStart=/usr/bin/ssh -L 0.0.0.0:{port}:/root/{slug}/console.sock\n"
    def remove(self, slug):
        self.active_units.discard(slug)
        for rel in [r for r in self.files if r.startswith(slug + "/") or r.endswith(f"/{slug}.yaml")]:
            del self.files[rel]
    def export_folder(self, slug):
        import io, tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for rel, (text, mode) in self.files.items():
                if rel.startswith(slug + "/"):
                    data = text.encode()
                    info = tarfile.TarInfo(rel); info.size, info.mode = len(data), mode
                    tf.addfile(info, io.BytesIO(data))
        return buf.getvalue()


def test_remote_machine_create_status_secret_remove(root, monkeypatch):
    from inkbox_claude import machines
    fake = FakeRemote()
    real = machines.driver_for
    monkeypatch.setattr(machines, "driver_for", lambda key, runner=None: fake if key == "sandbox" else real(key, runner))
    sd = FakeSystemd()
    row = instances.create("Far Away", machine="sandbox", agent="jev", runner=sd, wait_s=1)
    assert row["machine"] == "sandbox" and row["healthy"] and row["unit_state"] == "active"
    assert row["folder"] == "/root/far-away" and row["missing"] == ["TYPESAFE_API_KEY", "DEEPSEEK_API_KEY"]
    # Its files are on the machine, not here; the profile is mirrored here; a link unit runs here.
    assert not (root / "far-away").exists()
    assert "far-away/.env" in fake.files and fake.files["far-away/.env"][1] == 0o600
    prof = yaml.safe_load(fake.files[".config/blatbot-instances/far-away.yaml"][0])
    assert prof["env"]["INKBOX_BRIDGE_HOST"] == "127.0.0.1" and prof["env"]["GATE_DB_PATH"] == "/root/far-away/gate.db"
    assert prof["env"]["CONSOLE_LINK_SOCKET"] == "/root/far-away/console.sock"
    assert "PartOf" not in fake.units["far-away"] and "/root/.blatbot/app/.venv/bin/inkbox-claude run" in fake.units["far-away"]
    assert (root / ".config" / "systemd" / "user" / "blatbot-far-away-link.service").exists()
    assert ["systemctl", "--user", "enable", "blatbot-far-away-link"] in sd.calls and ["systemctl", "--user", "restart", "blatbot-far-away-link"] in sd.calls
    # A key goes into the env file on the machine.
    row = instances.set_secret("far-away", "TYPESAFE_API_KEY", "ts-remote-123456", runner=sd, wait_s=1)
    assert "TYPESAFE_API_KEY=ts-remote-123456" in fake.files["far-away/.env"][0]
    assert row["missing"] == ["DEEPSEEK_API_KEY"] and ("restart", "far-away") in fake.calls
    instances.remove("far-away", runner=sd)
    assert "far-away/.env" not in fake.files and instances.find("far-away") is None
    assert not (root / ".config" / "systemd" / "user" / "blatbot-far-away-link.service").exists()


def test_machine_options_and_named_targets(root):
    from inkbox_claude import machines
    opts = {o["key"]: o for o in instances.options()["machine"]}
    assert opts["night-owl"]["available"] and opts["night-owl"]["default"]
    assert opts["vercel"]["available"] is False and opts["aws"]["available"] is False
    with pytest.raises(instances.InstanceError):
        instances.create("On Vercel", machine="vercel", runner=FakeSystemd(), wait_s=1)
    with pytest.raises(instances.InstanceError):
        instances.create("On Aws", machine="aws", runner=FakeSystemd(), wait_s=1)
    assert not (root / "on-vercel").exists() and not (root / "on-aws").exists()


def test_move_local_to_remote_and_back(root, monkeypatch):
    from inkbox_claude import machines
    fake = FakeRemote()
    real = machines.driver_for
    monkeypatch.setattr(machines, "driver_for", lambda key, runner=None: fake if key == "sandbox" else real(key, runner))
    sd = FakeSystemd()
    instances.create("Mover", runner=sd, wait_s=1)
    (root / "mover" / "gate.db").write_text("db")
    row = instances.configure("mover", machine="sandbox", runner=sd, wait_s=1)
    assert row["machine"] == "sandbox" and fake.files["mover/gate.db"][0] == "db"
    assert not (root / "mover").exists()
    row = instances.configure("mover", machine="night-owl", runner=sd, wait_s=1)
    assert row["machine"] == "night-owl" and (root / "mover" / "gate.db").read_text() == "db"
    assert "mover/gate.db" not in fake.files
    assert _env(root, "mover")["GATE_DB_PATH"] == f"{root}/mover/gate.db"


def test_setting_an_ssh_machine_host(root):
    from inkbox_claude import machines
    with pytest.raises(machines.MachineError):
        machines.set_machine("vercel", "example.com")
    with pytest.raises(machines.MachineError):
        machines.set_machine("aws", "bad host; rm -rf /")
    entry = machines.set_machine("aws", "ec2-1-2-3-4.compute.amazonaws.com", "ubuntu")
    assert entry["driver"] == "ssh" and entry["host"].startswith("ec2-") and entry["user"] == "ubuntu"
    assert machines.public_key().startswith("ssh-ed25519 ")
    assert machines.available(machines.get("aws")) is True


# -- contact identity: each bot's own email, phone, lines and Telegram bot ---------------------

def test_contacts_are_missing_until_entered_and_never_shared(root, monkeypatch):
    from inkbox_claude import contacts
    monkeypatch.setattr(contacts, "identity", lambda key, handle, ck: (
        {"email": f"{handle}@inkboxmail.example", "phone": "+15550001111", "imessage": True, "whatsapp": False} if key else {}))
    (root / "blatbot" / ".env").write_text((root / "blatbot" / ".env").read_text()
                                           + "TELEGRAM_BOT_TOKEN=12345:" + "B" * 35 + "\nINKBOX_IDENTITY=blatbot\n")
    sd = FakeSystemd()
    row = instances.create("Contact Bot", runner=sd, wait_s=1)
    rows = {r["kind"]: r for r in row["contacts"]}
    assert all(r["missing"] for r in rows.values())
    assert [f["name"] for f in rows["email"]["fields"]] == ["INKBOX_API_KEY", "INKBOX_IDENTITY"]
    assert rows["telegram"]["where"] == "https://t.me/BotFather" and rows["phone"]["where"] == "https://inkbox.ai"
    # Blatbot's own Telegram bot and Inkbox handle are refused: never two bots on one identity.
    with pytest.raises(instances.InstanceError):
        instances.set_secret("contact-bot", "TELEGRAM_BOT_TOKEN", "12345:" + "B" * 35, runner=sd, wait_s=1)
    with pytest.raises(instances.InstanceError):
        instances.set_value("contact-bot", "INKBOX_IDENTITY", "blatbot", runner=sd, wait_s=1)
    with pytest.raises(instances.InstanceError):
        instances.set_secret("contact-bot", "TELEGRAM_BOT_TOKEN", "not-a-token-at-all", runner=sd, wait_s=1)
    row = instances.set_secret("contact-bot", "TELEGRAM_BOT_TOKEN", "67890:" + "C" * 35, runner=sd, wait_s=1)
    row = instances.set_value("contact-bot", "TELEGRAM_BOT_NAME", "contact_test_bot", runner=sd, wait_s=1)
    tg = {r["kind"]: r for r in row["contacts"]}["telegram"]
    assert tg["value"] == "@contact_test_bot" and not tg["missing"] and "C" * 35 not in str(row)
    row = instances.set_value("contact-bot", "INKBOX_IDENTITY", "contact-bot-id", runner=sd, wait_s=1)
    row = instances.set_secret("contact-bot", "INKBOX_API_KEY", "ink-key-123456", runner=sd, wait_s=1)
    rows = {r["kind"]: r for r in row["contacts"]}
    assert rows["email"]["value"] == "contact-bot-id@inkboxmail.example" and rows["imessage"]["value"] == "+15550001111"
    assert rows["whatsapp"]["missing"] and _env(root, "contact-bot")["INKBOX_OFFLINE"] == "0"
    # A second bot cannot take the first one's Telegram bot.
    instances.create("Second Contact", runner=sd, wait_s=1)
    with pytest.raises(instances.InstanceError):
        instances.set_secret("second-contact", "TELEGRAM_BOT_TOKEN", "67890:" + "C" * 35, runner=sd, wait_s=1)
    # Removing the Inkbox key puts the bot back offline.
    instances.set_secret("contact-bot", "INKBOX_API_KEY", "", runner=sd, wait_s=1)
    assert _env(root, "contact-bot")["INKBOX_OFFLINE"] == "1"


def test_identity_that_breaks_start_is_taken_out(root, monkeypatch):
    sd = FakeSystemd()
    instances.create("Fragile", runner=sd, wait_s=1)
    calls = {"n": 0}

    def flaky(port, timeout=2.0):
        calls["n"] += 1
        return calls["n"] != 1      # the first health check after the key fails
    with pytest.raises(instances.InstanceError):
        instances.set_secret("fragile", "INKBOX_API_KEY", "ink-key-123456", runner=sd, wait_s=0, health_fn=flaky)
    assert "INKBOX_API_KEY" not in instances.env_names(instances.find("fragile"))
    assert _env(root, "fragile")["INKBOX_OFFLINE"] == "1"


def test_console_trusts_the_link_socket_not_loopback(tmp_path, monkeypatch):
    import asyncio
    import aiohttp
    from aiohttp import web
    from inkbox_claude.console import access

    import tempfile
    sock = str(Path(tempfile.mkdtemp(prefix="cl", dir="/tmp")) / "c.sock")   # AF_UNIX paths are short
    monkeypatch.setenv("CONSOLE_LINK_SOCKET", sock)

    async def ok(request):
        return web.json_response({"ok": True})

    async def go():
        app = web.Application(middlewares=[access.tailnet_gate])
        app.router.add_get("/console/api/people", ok)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        await web.UnixSite(runner, sock).start()
        port = runner.addresses[0][1]
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(f"http://127.0.0.1:{port}/console/api/people") as r:
                    assert r.status == 404          # loopback TCP: never trusted
            async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=sock)) as s:
                async with s.get("http://link/console/api/people") as r:
                    assert r.status == 200          # the link socket: trusted
        finally:
            await runner.cleanup()
    asyncio.run(go())


def test_removed_graph_group_is_purged_again_later(root, monkeypatch):
    with open(root / "blatbot" / ".env", "a") as fh:
        fh.write("GRAPHITI_URL=http://127.0.0.1:8009\n")
    purged = []
    monkeypatch.setattr(instances, "purge_graph", lambda g, runner=None: purged.append(g) or True)
    sd = FakeSystemd()
    instances.create("Graph Gone", memory="graph", runner=sd, wait_s=1)
    instances.remove("graph-gone", runner=sd)
    assert purged == ["bot_graph_gone"]
    instances._LAST_PURGE[0] = 0.0
    instances.purge_removed(sd)
    assert purged == ["bot_graph_gone", "bot_graph_gone"]
    instances.purge_removed(sd)              # not again within ten minutes
    assert len(purged) == 2


def test_remote_graph_bots_each_get_their_own_tunnel(root, monkeypatch):
    from inkbox_claude import machines
    with open(root / "blatbot" / ".env", "a") as fh:
        fh.write("GRAPHITI_URL=http://127.0.0.1:8009\n")
    fake = FakeRemote()
    real = machines.driver_for
    monkeypatch.setattr(machines, "driver_for", lambda key, runner=None: fake if key == "sandbox" else real(key, runner))
    sd = FakeSystemd()
    a = instances.create("Remote Plain", machine="sandbox", runner=sd, wait_s=1)
    b = instances.create("Remote Graphy", machine="sandbox", memory="graph", runner=sd, wait_s=1)
    assert fake.links["remote-plain"] == (0, 0)
    assert fake.links["remote-graphy"] == (8009, b["port"] + 10000)
    assert f"GRAPHITI_URL=http://127.0.0.1:{b['port'] + 10000}" in fake.files["remote-graphy/.env"][0]
    assert "GRAPHITI_URL" not in fake.files["remote-plain/.env"][0]
    instances.configure("remote-plain", memory="graph", runner=sd, wait_s=1)
    assert fake.links["remote-plain"] == (8009, a["port"] + 10000)
    assert f"GRAPHITI_URL=http://127.0.0.1:{a['port'] + 10000}" in fake.files["remote-plain/.env"][0]

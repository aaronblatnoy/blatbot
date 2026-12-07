"""Container entrypoint: make the bot's folder and profile in /data on first start, then run the
gateway. The same profile, env names and choices as a bot made from the dashboard."""

import json
import os
import shutil
import sys
from pathlib import Path

import yaml

data = Path(os.environ.get("BOT_DATA") or "/data")
os.environ.setdefault("BLATBOT_INSTANCES_ROOT", str(data.parent))
os.environ.setdefault("BLATBOT_INSTANCES_DIR", str(data / ".registry"))

from inkbox_claude import instances  # noqa: E402

os.environ.setdefault("SERVER_NAME", "a container")
title = " ".join((os.environ.get("BOT_NAME") or "Bot").split())
slug = instances.slugify(title) or "bot"
owner = " ".join((os.environ.get("BOT_OWNER") or "").split())
port = int(os.environ.get("BOT_PORT") or 8781)
profile = data / "profile.yaml"

if not profile.exists():
    for sub in ("home", "logs", "exec", "media", "vault"):
        (data / sub).mkdir(parents=True, exist_ok=True)
    memory = (os.environ.get("BOT_MEMORY") or instances.DEFAULT_MEMORY).lower()
    if memory == "graph" and not instances.graph_url():
        sys.exit("BOT_MEMORY=graph needs GRAPHITI_URL in the container's environment.")
    agent, model, agent_env = instances._agent_env(os.environ.get("BOT_AGENT") or "", os.environ.get("BOT_MODEL") or "")
    env = instances._profile_env(slug, title, owner, port, data, bind="0.0.0.0")
    env.update({k: v for k, v in instances._memory_env(memory, slug, data).items() if v is not None})
    env.update({k: v for k, v in agent_env.items() if v is not None})
    env["CONNECTIONS_LINK_BASE"] = os.environ.get("BOT_PUBLIC_URL") or f"http://127.0.0.1:{port}"
    env.pop("CONSOLE_ALLOWED_ORIGINS", None)
    if os.environ.get("CONSOLE_ALLOWED_ORIGINS"):
        env["CONSOLE_ALLOWED_ORIGINS"] = os.environ["CONSOLE_ALLOWED_ORIGINS"]
    if not (data / ".env").exists():
        instances._write_private(data / ".env", "\n".join(instances._fresh_secrets(owner or "-", memory)) + "\n")
    if not (data / "scopes.yaml").exists():
        shutil.copyfile(instances.app_dir() / "deploy" / "instances" / "new" / "scopes.yaml", data / "scopes.yaml")
    if not (data / "home" / ".claude.json").exists():
        instances._write_private(data / "home" / ".claude.json", json.dumps({"mcpServers": {}}) + "\n")
    doc = {"name": slug, "description": f"{title}, in a container",
           "meta": {"title": title, "owner": owner, "port": port, "folder": str(data), "memory": memory,
                    "agent": agent, "model": model, "machine": "container"},
           "env_files": [str(data / ".env")], "env": env}
    instances._write_private(profile, yaml.safe_dump(doc, sort_keys=False), 0o644)

os.environ["INSTANCE_PROFILE"] = str(profile)
os.environ["HOME"] = str(data / "home")
os.execvp("inkbox-claude", ["inkbox-claude", "run"])

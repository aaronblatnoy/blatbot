"""Which agent handles a bot's runs: one named driver per agent, chosen per bot.

The gateway (inbox, task picking, permissions, memory, timers, outbox) is the same for every bot;
the agent is the part that does the work of an approved request. Each driver says:

  key / title / logo   its name, and the real organization's domain for its logo
  executor             the gateway executor it runs as (GATE_EXECUTOR: "claude" or "jev")
  model_var / models   the setting that holds its model, and the models offered
  keys                 the secrets it needs in the bot's own env file (entered on the dashboard)
  signin               how a person signs it in: "claude" (the CLI's own sign-in, per bot HOME)
                       or "keys" (the keys above)
  holds_writes         True: the agent runs every write through the gateway's permission hook, so
                       a write can be held for the owner's yes. Only such an agent may run a bot; an
                       agent CLI without it (installable in the runner terminal) is never offered.

A bot's profile carries GATE_AGENT (the driver key) plus whatever the driver's env() sets. The
gateway reads GATE_EXECUTOR as before, so the built-in bots (which set no GATE_AGENT) run
exactly as they did.

Adding another agent is one more entry in DRIVERS plus its executor: a class with the same
`run(req, context=...) -> status` contract as gate/executor.py's Executor and gate/jevagent.py's
JevAgent, selected in gate/manager.py where GATE_EXECUTOR is read. No outside-model agent is
registered here.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

DRIVERS: Dict[str, Dict[str, Any]] = {
    "claude_code": {
        "title": "Claude Code", "logo": "claude.ai", "executor": "claude",
        "model_var": "CLAUDE_MODEL", "models": ["sonnet", "opus", "haiku", "fable"], "default_model": "sonnet",
        "keys": [], "signin": "claude", "holds_writes": True,
    },
    "jev": {
        "title": "Jev", "logo": "typesafe.ai", "executor": "jev",
        "model_var": "DEEPSEEK_MODEL", "models": ["deepseek-chat", "deepseek-reasoner"], "default_model": "deepseek-chat",
        "keys": ["TYPESAFE_API_KEY", "DEEPSEEK_API_KEY"], "signin": "keys", "holds_writes": True,
    },
}
DEFAULT = "claude_code"
KEY_TITLES = {"TYPESAFE_API_KEY": "TypeSafe key", "DEEPSEEK_API_KEY": "DeepSeek key"}
KEY_LOGOS = {"TYPESAFE_API_KEY": "typesafe.ai", "DEEPSEEK_API_KEY": "deepseek.com"}


def get(key: str) -> Optional[Dict[str, Any]]:
    d = DRIVERS.get(str(key or "").strip().lower())
    return d if d and d.get("holds_writes") else None


def env(key: str, model: str = "") -> Dict[str, Optional[str]]:
    """The profile env for running a bot on this agent with this model. None removes a key."""
    d = get(key)
    if d is None:
        raise ValueError("No such agent.")
    model = (model or d["default_model"]).strip()
    if model not in d["models"]:
        raise ValueError("That model is not offered for this agent.")
    out: Dict[str, Optional[str]] = {"GATE_AGENT": key, "GATE_EXECUTOR": d["executor"]}
    for other in DRIVERS.values():                      # one agent's model never lingers on another
        out.setdefault(other["model_var"], None)
    out[d["model_var"]] = model
    if d["executor"] == "claude":
        out["GATE_FAST_MODEL"] = model                  # ordinary requests; hard ones keep the strong model
        out["GATE_EXECUTOR_FALLBACK"] = "claude"
    else:
        out["GATE_FAST_MODEL"] = None
        # Without its own Claude sign-in a Jev bot has nothing to fall back to.
        out["GATE_EXECUTOR_FALLBACK"] = "none"
    return out


def keys_present(key: str, have: List[str]) -> bool:
    d = get(key) or {}
    return all(k in have for k in d.get("keys") or [])


def options() -> List[Dict[str, Any]]:
    return [{"key": k, "title": d["title"], "logo": d["logo"], "models": list(d["models"]),
             "default_model": d["default_model"], "signin": d["signin"],
             "keys": [{"name": k, "title": KEY_TITLES.get(k, k), "logo": KEY_LOGOS.get(k, "")} for k in d["keys"]],
             "available": True, "default": k == DEFAULT} for k, d in DRIVERS.items() if d.get("holds_writes")]


def running() -> str:
    """The driver this process runs as (GATE_AGENT, else from GATE_EXECUTOR)."""
    got = (os.getenv("GATE_AGENT") or "").strip().lower()
    if got in DRIVERS:
        return got
    ex = (os.getenv("GATE_EXECUTOR") or "claude").strip().lower()
    return next((k for k, d in DRIVERS.items() if d["executor"] == ex), DEFAULT)

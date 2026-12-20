"""Command-line entry points: setup, run, start/stop/status/restart, doctor, whoami."""

from __future__ import annotations

import argparse
import json
import os
import sys

try:
    from . import daemon
    from .bootstrap import bootstrap
    from .config import inkbox_client_kwargs, read_config
    from .doctor import print_doctor
    from .setup_wizard import interactive_setup
except ImportError:  # pragma: no cover - direct local import/test fallback
    import daemon
    from bootstrap import bootstrap
    from config import inkbox_client_kwargs, read_config
    from doctor import print_doctor
    from setup_wizard import interactive_setup


def _cmd_whoami() -> int:
    cfg = read_config()
    if not cfg.api_key or not cfg.identity:
        print("INKBOX_API_KEY / INKBOX_IDENTITY not set — run doctor first.")
        return 1
    from inkbox import Inkbox

    identity = Inkbox(**inkbox_client_kwargs(cfg.api_key, cfg.base_url)).get_identity(cfg.identity)
    mailbox = getattr(identity, "mailbox", None)
    phone = getattr(identity, "phone_number", None)
    print(f"handle:   {identity.agent_handle}")
    print(f"email:    {getattr(mailbox, 'email_address', None) or '-'}")
    print(f"phone:    {getattr(phone, 'number', None) or '-'}")
    print(f"imessage: {'enabled' if getattr(identity, 'imessage_enabled', False) else 'disabled'}")
    print(f"project:  {cfg.project_dir}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI dispatcher.

    Args:
        argv (list[str] | None): Argument vector; defaults to sys.argv[1:].

    Returns:
        int: Process exit code.
    """
    parser = argparse.ArgumentParser(
        prog="inkbox-claude",
        description="Talk to Claude Code over email, SMS, iMessage, and voice via Inkbox.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup", help="run the interactive setup wizard")
    bootstrap_parser = sub.add_parser("bootstrap", help="configure an existing identity without prompts")
    bootstrap_parser.add_argument("--identity", required=True)
    bootstrap_parser.add_argument("--api-key-stdin", action="store_true")
    bootstrap_parser.add_argument("--base-url", default="")
    bootstrap_parser.add_argument("--project-dir", default="")
    bootstrap_parser.add_argument("--voice-ai", action="store_true")
    bootstrap_parser.add_argument("--voice-ai-instructions-file")
    bootstrap_parser.add_argument("--rotate-signing-key", action="store_true")
    bootstrap_parser.add_argument("--start-gateway", action="store_true")
    sub.add_parser("run", help="run the bridge gateway in the foreground")
    sub.add_parser("start", help="start the bridge gateway in the background")
    sub.add_parser("stop", help="stop the background bridge gateway")
    sub.add_parser("restart", help="restart the background bridge gateway")
    sub.add_parser("status", help="show whether the background gateway is running")
    scopes_p = sub.add_parser("scopes", help="list, check or sync the capability registry (scopes.yaml in the private folder)")
    scopes_p.add_argument("scopes_command", choices=["list", "check", "sync", "annotations"])
    scopes_p.add_argument("--host-only", action="store_true",
                          help="sync local host tools without contacting external servers")
    tools_p = sub.add_parser("tools", help="the tool table: seed it from today's code (seed), or list it (list)")
    tools_p.add_argument("tools_command", choices=["seed", "list"])
    tools_p.add_argument("--dry-run", action="store_true", help="seed: report what would be written, write nothing")
    tools_p.add_argument("--json", action="store_true", help="print the report or the table as JSON")
    tools_p.add_argument("--unclassified", action="store_true", help="list: only the tools with no class")
    tools_p.add_argument("--db", default="", help="the gate database (default: the gateway's own)")
    conn_p = sub.add_parser("connections", help="this bot's own connection registry: list, import, check, mac-sync")
    conn_p.add_argument("connections_command", choices=["list", "import", "check", "mac-sync"])
    conn_p.add_argument("names", nargs="*", help="import: only these servers")
    conn_p.add_argument("--replace", action="store_true", help="import: refresh servers already in the registry")
    conn_p.add_argument("--live", action="store_true", help="check: start each scoped server both ways")
    conn_p.add_argument("--json", action="store_true", help="check: print the report as JSON")
    conn_p.add_argument("--dry-run", action="store_true",
                        help="mac-sync: map and check the servers without starting them or saving anything")
    conn_p.add_argument("--status", action="store_true", help="mac-sync: show what the last sync left, then stop")
    uninstall_parser = sub.add_parser("uninstall", help="remove the background service and launcher")
    uninstall_parser.add_argument(
        "--purge", action="store_true",
        help="also delete config, logs, and sessions in ~/.inkbox-claude",
    )
    profile_p = sub.add_parser("profile", help="show what an instance profile sets (names and sources, never values)")
    profile_p.add_argument("path", nargs="?", default="", help="profile file; default $INSTANCE_PROFILE")
    inst_p = sub.add_parser("instance", help="create, list, sign in or remove a gateway instance (same code as the dashboard)")
    inst_sub = inst_p.add_subparsers(dest="instance_command", required=True)
    create_p = inst_sub.add_parser("create", help="create and start a new instance from a name")
    create_p.add_argument("name", nargs="+")
    create_p.add_argument("--owner", default="", help="the owner's name (default: this server's owner)")
    create_p.add_argument("--memory", default="", choices=["", "local", "graph", "none"],
                          help="long-term memory: local (own store, default), graph (own graph group) or none")
    create_p.add_argument("--agent", default="", choices=["", "claude_code", "jev"], help="which agent handles its runs")
    create_p.add_argument("--model", default="", help="the agent's model (default: the agent's own default)")
    create_p.add_argument("--machine", default="", help="where it lives and runs (a name from machines.yaml; default this server)")
    set_p = inst_sub.add_parser("set", help="change a created instance's choices and restart it")
    set_p.add_argument("slug")
    set_p.add_argument("--memory", default="", choices=["", "local", "graph", "none"])
    set_p.add_argument("--agent", default="", choices=["", "claude_code", "jev"])
    set_p.add_argument("--model", default="")
    set_p.add_argument("--machine", default="", help="move the whole bot to this machine")
    inst_sub.add_parser("list", help="every instance and its state")
    login_p = inst_sub.add_parser("login", help="sign an instance's agent in to its own Claude account")
    login_p.add_argument("slug")
    remove_p = inst_sub.add_parser("remove", help="stop an instance and delete its unit, folder and database")
    remove_p.add_argument("slug")
    remove_p.add_argument("--yes", action="store_true", help="confirm the deletion")
    mem_p = sub.add_parser("memory", help="long-term memory: what keeping pointers would change (dry run), and the step;"
                                          " origins: how many items' chats are confirmed (read only)")
    mem_p.add_argument("memory_command", choices=["pointers", "origins"])
    mem_p.add_argument("--apply", action="store_true", help="make the change, in resumable batches, backup first")
    mem_p.add_argument("--batch", type=int, default=100, help="episodes per batch with --apply")
    mem_p.add_argument("--max-batches", type=int, default=0, help="stop after this many batches (0 = all)")
    mem_p.add_argument("--backup", default="", help="--apply: the backup file the replaced words are appended to")
    mem_p.add_argument("--state", default="", help="--apply: where the place reached is kept (resumable)")
    mem_p.add_argument("--undo", default="", help="put back every episode a backup file holds")
    mem_p.add_argument("--db", default="", help="the gate store (default $GATE_PG_URL or $GATE_DB_PATH)")
    mem_p.add_argument("--json", action="store_true", help="the dry run's report as JSON")
    mem_p.add_argument("--open-outside", action="store_true",
                       help="open each mail and chat-account original through its read tool to confirm it (reads only)")
    sub.add_parser("doctor", help="check configuration and dependencies")
    sub.add_parser("whoami", help="show the bridged Inkbox identity")

    args = parser.parse_args(argv)
    if args.command == "scopes":
        from .scopes_cli import run as scopes_run
        return scopes_run(args)
    if args.command == "tools":
        from .gate import toolseed
        return toolseed.cli(args)
    if args.command == "connections":
        from .connections_cli import run as connections_run
        return connections_run(args)
    if args.command == "memory":
        if args.memory_command == "origins":
            from .gate import memorigin
            return memorigin.cli(args)
        from .gate import memconvert
        return memconvert.cli(args)
    if args.command == "instance":
        from . import instances
        return instances.cli(args)
    if args.command == "profile":
        from . import profile as _profile
        path = args.path or os.getenv(_profile.PROFILE_ENV, "")
        if not path:
            print("no profile given and INSTANCE_PROFILE is not set")
            return 1
        print("\n".join(_profile.describe(path)))
        return 0
    if args.command == "setup":
        interactive_setup()
        return 0
    if args.command == "bootstrap":
        api_key = sys.stdin.read().strip() if args.api_key_stdin else os.getenv("INKBOX_API_KEY", "").strip()
        instructions = None
        if args.voice_ai_instructions_file:
            instructions = open(args.voice_ai_instructions_file, encoding="utf-8").read()
        result = bootstrap(
            identity_handle=args.identity,
            api_key=api_key,
            base_url=args.base_url,
            project_dir=args.project_dir,
            voice_ai=args.voice_ai,
            voice_ai_instructions=instructions,
            rotate_signing_key=args.rotate_signing_key,
            start_gateway=args.start_gateway,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result.get("status") == "configured" else 2
    if args.command == "run":
        return daemon.run_foreground()
    if args.command == "start":
        return daemon.start()
    if args.command == "stop":
        return daemon.stop()
    if args.command == "restart":
        return daemon.restart()
    if args.command == "status":
        return daemon.status()
    if args.command == "uninstall":
        return daemon.uninstall(purge=getattr(args, "purge", False))
    if args.command == "doctor":
        return print_doctor()
    if args.command == "whoami":
        return _cmd_whoami()
    return 2


if __name__ == "__main__":
    sys.exit(main())

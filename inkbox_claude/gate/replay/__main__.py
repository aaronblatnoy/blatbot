"""python -m inkbox_claude.gate.replay snapshot | run | compare | show | new (see runner.py)."""
from __future__ import annotations

import argparse
import sys

from . import runner


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m inkbox_claude.gate.replay",
                                description="Replay real exchanges through the gate and check them.")
    p.add_argument("--dir", default="", help="the replays folder (default: the instance's private/replays)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("snapshot", help="freeze the live store into the replays folder (read-only dump)")
    r = sub.add_parser("run", help="run the cases against a checkout")
    r.add_argument("--code", default="", help="the checkout to replay (default: the current folder)")
    r.add_argument("--case", action="append", help="only this case (repeatable)")
    r.add_argument("--label", default="", help="a name for this run's results")
    r.add_argument("--jobs", type=int, default=3, help="cases run at once")
    r.add_argument("--max-usd", type=float, default=5.0, help="stop starting cases past this model spend")
    r.add_argument("--python", default="", help="the interpreter with the bot's packages")
    r.add_argument("--keep", action="store_true", help="keep the job folder")
    r.add_argument("--observe", action="store_true", help="record connections instead of refusing them")
    r.add_argument("--runs", type=int, default=1, help="run every case this many times; the table gives passes of N")
    r.add_argument("--understand", default="", choices=["", "off", "shadow", "on"],
                   help="the one-step reading for these runs (on: in place of the chain); empty: as the store has it")
    r.add_argument("--no-brain", action="store_true",
                   help="long-term memory off (by default it is read as of each message, read-only)")
    r.add_argument("--no-sandbox", action="store_true", help=argparse.SUPPRESS)
    c = sub.add_parser("compare", help="two runs side by side")
    c.add_argument("a")
    c.add_argument("b")
    s = sub.add_parser("show", help="one case's recorded outcome")
    s.add_argument("run")
    s.add_argument("case")
    s.add_argument("--lines", type=int, default=25)
    n = sub.add_parser("new", help="a case file to fill in, from an inbox event")
    n.add_argument("event", type=int)
    args = p.parse_args(argv)
    base = args.dir or runner.private_dir()
    if args.cmd == "snapshot":
        print(runner.snapshot(base))
        return 0
    if args.cmd == "run":
        return runner.run(args)
    if args.cmd == "compare":
        return runner.compare(args.a, args.b, base)
    if args.cmd == "show":
        return runner.show(args.run, args.case, base, args.lines)
    return runner.new_case(args.event, base)


if __name__ == "__main__":
    sys.exit(main())

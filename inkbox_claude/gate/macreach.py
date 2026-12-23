"""How far a command on the owner's Mac may reach, decided before it runs and held there by the Mac's kernel.

A command's class in the tool table (gate/toolclass.py) comes from the level that will really be enforced on it
(gate/macctl.py: look, folder, home), never from reading the command:

- look: nothing on the Mac can be changed but the command's own temp folder. A read: it never asks.
- folder: the same, plus writes inside one folder this task made under ~/agent-files. A write in the assistant's own
  workspace: it runs in a task the owner started; every other kind of run asks, as before.
- home: writes anywhere the Mac allows. A hard write: it asks, and his yes covers the same request's later commands
  at this level (gate/carry.py).

effective() puts the level on the call: "home" only when the run asked for it by name, "folder" when the command works
in a folder the task made, else "look". The permission hook classes that call, and run() sends exactly that level: it
works the level out again and never sends a wider one than the hook could have let through. A run that needs more is
told so and asks with reach "home".

The Mac says which levels it knows with every heartbeat (gate/ccsend.py). One that names none is an older copy: the
command keeps the tool's own class, a hard write, and is held. The levels travel as their own operation, which an
older copy refuses, so a command meant to look only can never run wide there.

Which folders a task made is what the Mac reported when it made them (path, device, inode), kept on the request that
made them and read across the task's requests. A move into one ends it: it then holds more than the task's own work.
"""

from __future__ import annotations

import logging
import posixpath
import re
import time
from typing import Any, Dict, List, Optional

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

from . import macctl
from .macctl import FOLDER, HOME, LOOK, REACHES

logger = logging.getLogger(__name__)

TOOL = "mcp__host__mac_shell"
KEY = "mac_folders"
KEEP_MAX = 20


def _mac() -> Dict[str, Any]:
    from . import ccsend
    said = ccsend.mac_says().get("control")
    return said if isinstance(said, dict) else {}


def supported() -> bool:
    """Whether the Mac on the link now holds commands to every level this gateway may ask for."""
    try:
        return set(REACHES) <= set(_mac().get("reaches") or [])
    except Exception:  # noqa: BLE001 - what the Mac knows cannot be told: as an older copy
        return False


# ---------------------------------------------------------------------------------------------
# the folders a task made
# ---------------------------------------------------------------------------------------------

def folders(manager: Any, req: Any) -> List[Dict[str, Any]]:
    """The folders this request's task made on the Mac and still counts as its own, newest first."""
    store = getattr(manager, "store", None)
    if store is None or req is None:
        return []
    reqs: Dict[int, Any] = {}
    try:
        fresh = store.get_request(int(req.id)) or req
        reqs[int(fresh.id)] = fresh
        task = store.task_id_for_request(int(fresh.id))
        if task:
            for r in store.requests_for_task(int(task)):
                reqs[int(r.id)] = r
    except Exception:  # noqa: BLE001 - unknown: none, so the command only looks
        logger.warning("[macreach] #%s its task's folders could not be read", getattr(req, "id", "?"), exc_info=True)
        return []
    made: List[Dict[str, Any]] = []
    ended: List[Dict[str, Any]] = []
    for r in reqs.values():
        for f in (getattr(r, "status", None) or {}).get(KEY) or []:
            if isinstance(f, dict) and f.get("path"):
                (ended if f.get("ended") else made).append(f)
    gone = {(f["path"], f.get("dev"), f.get("ino")) for f in ended}
    made = [f for f in made if (f["path"], f.get("dev"), f.get("ino")) not in gone]
    return sorted(made, key=lambda f: float(f.get("at") or 0), reverse=True)


def _keep(manager: Any, req: Any, entry: Dict[str, Any]) -> None:
    store = getattr(manager, "store", None)
    if store is None or req is None:
        return
    fresh = store.get_request(int(req.id)) or req
    rows = [f for f in (getattr(fresh, "status", None) or {}).get(KEY) or [] if isinstance(f, dict)]
    rows = (rows + [entry])[-KEEP_MAX:]
    store.put_status(int(req.id), KEY, rows)
    if isinstance(getattr(req, "status", None), dict):
        req.status[KEY] = rows


def note(manager: Any, req: Any, res: Dict[str, Any]) -> None:
    """What a file operation on the Mac means for the task's own folders, from the Mac's own answer."""
    try:
        made = res.get("made")
        if res.get("ok") and isinstance(made, dict) and made.get("path") and made.get("ino"):
            _keep(manager, req, {"path": str(made["path"]), "dev": made.get("dev"), "ino": made.get("ino"),
                                 "at": time.time()})
        moved = res.get("moved")
        if res.get("ok") and isinstance(moved, dict):
            src, dst = str(moved.get("from") or ""), str(moved.get("to") or "")
            for f in folders(manager, req):
                if _within(dst, f["path"]) and not _within(src, f["path"]):
                    _keep(manager, req, {**f, "ended": time.time()})
    except Exception:  # noqa: BLE001 - a folder not noted only means a later command there looks, or asks
        logger.warning("[macreach] #%s the folder it made could not be noted", getattr(req, "id", "?"), exc_info=True)


def keep(manager: Any, req: Any, out: Dict[str, Any]) -> None:
    """A run's final status replaces the request's stored one: its folders are carried into it."""
    try:
        fresh = manager.store.get_request(int(req.id))
        rows = (getattr(fresh, "status", None) or {}).get(KEY)
        if rows:
            out[KEY] = rows
    except Exception:  # noqa: BLE001
        logger.warning("[macreach] #%s could not keep its folders", getattr(req, "id", "?"), exc_info=True)


# ---------------------------------------------------------------------------------------------
# the level of one command
# ---------------------------------------------------------------------------------------------

def _within(path: str, folder: str) -> bool:
    return bool(path) and (path == folder or path.startswith(folder.rstrip("/") + "/"))


def _from_home(path: str) -> str:
    """A path on the Mac as it reads from his home folder ("agent-files/x"), "" for one outside it."""
    text = str(path or "").strip() or "~"
    home = str(_mac().get("home") or "").rstrip("/")
    if text == "~" or text.startswith("~/"):
        text = text[2:]
    elif home and _within(text, home):
        text = text[len(home) + 1:]
    elif text.startswith("/"):
        return ""
    got = posixpath.normpath(text or ".")
    return "" if got.startswith("..") else got


_CD = re.compile(r"""^\s*cd\s+(?:"([^"$`]+)"|'([^']+)'|([^\s;&|"'$`()]+))\s*(?:&&|;|\n)""")


def folder_for(args: Dict[str, Any], own: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The task's own folder this command works in: the one its cwd is in, else the one it first changes into. This
    only picks which folder it may write in; the Mac's kernel holds it there."""
    command = str(args.get("command") or "")
    places = [_from_home(str(args.get("cwd") or "~"))]
    m = _CD.match(command)
    if m:
        to = next(g for g in m.groups() if g)
        places.append(_from_home(to if to.startswith(("~", "/")) else posixpath.join(places[0] or ".", to)))
    for place in places:
        for f in own:
            if _within(place, f["path"]):
                return f
    return None


def is_command(name: str, args: Optional[Dict[str, Any]]) -> bool:
    return name == TOOL and str((args or {}).get("action") or "").strip().lower() == "run"


def effective(req: Any, name: str, args: Dict[str, Any], manager: Any) -> Dict[str, Any]:
    """The call with the level it will be held to as its `reach` ("" when the Mac cannot hold it to one). Every
    other call is returned unchanged."""
    if not is_command(name, args):
        return args
    out = {k: v for k, v in args.items() if k != "reach"}
    if not supported():
        return out
    if str(args.get("reach") or "").strip().lower() == HOME:
        return {**out, "reach": HOME}
    return {**out, "reach": FOLDER if folder_for(args, folders(manager, req)) else LOOK}


def asks_home(name: str, args: Optional[Dict[str, Any]]) -> bool:
    """A command the run asked to run at the widest level."""
    return is_command(name, args) and str((args or {}).get("reach") or "").strip().lower() == HOME


# ---------------------------------------------------------------------------------------------
# running it
# ---------------------------------------------------------------------------------------------

def approved(req: Any, args: Dict[str, Any]) -> bool:
    """Whether this exact command is the held one he said yes to."""
    status = getattr(req, "status", None) or {}
    held, decision = status.get("deferred") or {}, status.get("deferred_decision") or {}
    return bool(decision.get("allow") and decision.get("id") and decision.get("id") == held.get("id")
                and held.get("name") == TOOL and dict(held.get("input") or {}) == dict(args or {}))


NO_LEVELS = ("Not run: the Mac's link is an older copy that cannot hold a command to looking only, so each command waits "
             f"for {_OWNER_FIRST}'s yes. Call it again; it will be held for him.")
LOOK_ONLY = ("This command could only look: nothing on the Mac but $TMPDIR could be changed. To build or change files, "
             "make a folder for this task with mac_files_write (action mkdir, ~/agent-files/<name>) and run it with "
             f"that folder as cwd: that needs no yes. Only if it must change something else of {_OWNER_FIRST}'s, call "
             "it again with reach \"home\", which waits for his yes.")
FOLDER_ONLY = ("This command could change only {folder} and $TMPDIR. Keep its output there. Only if it must change "
               f"something else of {_OWNER_FIRST}'s, call it again with reach \"home\", which waits for his yes.")


def _temp_name(manager: Any, req: Any) -> str:
    """The name of the temp folder this task's commands share on the Mac."""
    rid = getattr(req, "id", None)
    try:
        task = manager.store.task_id_for_request(int(rid)) if rid else None
    except Exception:  # noqa: BLE001 - its own then
        task = None
    return f"t{task}" if task else f"r{rid}" if rid else ""


def shell(args: Dict[str, Any], manager: Any, req: Any, *, confirmed: bool = False) -> str:
    """What mac_shell returns to the run. A command is sent at its own level; the widest one is sent only when the run
    asked for it by name (always a hard write to the permission hook) or when it is the call he said yes to."""
    args = dict(args or {})
    if not is_command(TOOL, args):
        return macctl.report(args, macctl.SHELL_OPS)
    yes = confirmed or approved(req, args)
    level = str(effective(req, TOOL, args, manager).get("reach") or "")
    sent = {k: v for k, v in args.items() if k not in ("reach", "action", "folder", "task")}
    if not level:
        if not (yes or asks_home(TOOL, args)):
            return NO_LEVELS
        return macctl.said(macctl.send("run", sent))
    if level == LOOK and yes:
        level = HOME            # held before the Mac knew the levels, and he said yes to it as it stood
    own = folder_for(args, folders(manager, req)) if level == FOLDER else None
    sent.update(reach=level, task=_temp_name(manager, req))
    if own:
        sent["folder"] = {k: own.get(k) for k in ("path", "dev", "ino")}
    res = macctl.send("run_in", sent)
    if res.get("ok") and res.get("reach") != level:
        # The Mac names the level it applied; anything else is said, never passed over.
        logger.error("[macreach] #%s asked for %s and the Mac answered %s", getattr(req, "id", "?"), level, res.get("reach"))
        return f"The Mac did not confirm how far this command could reach (asked for {level}). Do not run more commands."
    logger.info("[macreach] #%s a command ran at level %s ok=%s", getattr(req, "id", "?"), level, res.get("ok"))
    text = macctl.said(res)
    if res.get("write_denied"):
        text += "\n\n" + (LOOK_ONLY if level == LOOK else FOLDER_ONLY.format(folder="~/" + own["path"] if own else ""))
    return text


def files(args: Dict[str, Any], manager: Any, req: Any) -> str:
    """What mac_files_write returns to the run; a folder it made for the task is noted."""
    args = dict(args or {})
    op = str(args.get("action") or args.get("op") or "").strip().lower()
    if op not in macctl.FILE_OPS:
        return macctl.report(args, macctl.FILE_OPS)
    res = macctl.send(op, {k: v for k, v in args.items() if k not in ("action", "op")})
    note(manager, req, res)
    return macctl.said(res)

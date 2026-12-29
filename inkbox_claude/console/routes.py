"""aiohttp routes for the private console API.

The console's HTML/CSS/JS now live in the separate blatbot-console frontend repo and
are served by their own tiny static server. This module serves only /console/api/*
and the /console/events stream -- no page routes, no static asset routes.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import functools
import json
import logging
import time
from typing import Any, Awaitable, Callable, Dict, List
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from . import access, api, events


@web.middleware
async def clean_responses(request: web.Request, handler):
    """The one place every text the console API returns is cleaned: secrets masked, Blatbot's own
    wrapper text taken out, titles short and failure lines plain (gate/cleantext.py). It runs on
    the way out, so nothing stored is changed and no endpoint can forget it."""
    resp = await handler(request)
    if (not request.path.startswith("/console/api/") or not isinstance(resp, web.Response)
            or "json" not in (resp.content_type or "") or resp.body is None or resp.get(_CLEANED)):
        return resp
    try:
        resp.body = await _off(_clean_body, resp.body)
    except Exception:  # noqa: BLE001  a cleaning fault must never take a page down
        logging.getLogger(__name__).exception("console response cleaning failed for %s", request.path)
    return resp


# -- reads run off the event loop ----------------------------------------------------------------------------------
# The gateway is one process with one event loop, and the bot's own message handling runs on that loop too. A console
# read built on the loop held every other request, and the bot, until it was done: a page that asks for several
# reads at once got them one after another. A read's store work, its display pass and its JSON run on these threads
# instead. The store guards its one database connection with its own lock (gate/store.py), so its reads are safe
# from any thread; only a statement waits for another statement, never for another page's building.
_READS = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="console-read")
# Set on a response whose body is already cleaned, so clean_responses passes it by.
_CLEANED: Any = web.ResponseKey("console.cleaned", bool) if hasattr(web, "ResponseKey") else "console.cleaned"


async def _off(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """fn(*args, **kwargs) on a console read thread; the loop stays free while it runs."""
    return await asyncio.get_running_loop().run_in_executor(_READS, functools.partial(fn, *args, **kwargs))


def _clean_body(body: Any) -> bytes:
    """What clean_responses does to a JSON body (gate/cleantext.py)."""
    from ..gate import cleantext
    return json.dumps(cleantext.clean_data(json.loads(body)), ensure_ascii=False).encode("utf-8")


def _rendered(fn: Callable[..., Any], args: tuple, display: bool) -> bytes:
    """The body _json(fn(*args)) (or web.json_response, display=False) would carry once clean_responses ran."""
    data = fn(*args)
    text = json.dumps(api.display_data(data) if display else data)
    try:
        return _clean_body(text)
    except Exception:  # noqa: BLE001  a cleaning fault must never take a page down
        logging.getLogger(__name__).exception("console response cleaning failed for %s",
                                              getattr(fn, "__name__", "a read"))
        return text.encode("utf-8")


async def _json_off(fn: Callable[..., Any], *args: Any, display: bool = True) -> web.Response:
    """A read answered entirely off the loop: fn(*args), the display pass, the JSON and its cleaning. The same
    body and headers as _json(fn(*args)) (display=False: web.json_response(fn(*args)))."""
    resp = web.Response(body=await _off(_rendered, fn, args, display), content_type="application/json",
                        charset="utf-8")
    resp[_CLEANED] = True
    return resp


def _json(data: Any, status: int = 200) -> web.Response:
    return web.json_response(api.display_data(data), status=status)


def _manager(request: web.Request) -> Any:
    gateway = request.app["console.gateway"]
    manager = getattr(gateway, "sessions", None)
    if manager is None or getattr(manager, "store", None) is None:
        raise web.HTTPServiceUnavailable(
            text='{"error":"gate is not ready"}', content_type="application/json"
        )
    return manager


def _same_origin(request: web.Request) -> None:
    """A mutation must come from the console's own origin (the historical behavior,
    kept as a second layer) or from an origin named in CONSOLE_ALLOWED_ORIGINS -- the
    separate frontend's own origin, now that it is served by its own app rather than
    by this gateway. The tailnet_gate middleware in access.py is the first layer and
    runs on every /console/api/* request, read or write, before this one does."""
    origin = request.headers.get("Origin", "")
    parsed = urlsplit(origin)
    same_origin = bool(origin) and parsed.scheme in {"http", "https"} and parsed.netloc.lower() == request.host.lower()
    if same_origin or (origin and access.origin_allowed(origin)):
        return
    raise web.HTTPForbidden(
        text='{"error":"cross-origin mutation rejected"}', content_type="application/json"
    )


async def _payload(request: web.Request) -> Dict[str, Any]:
    try:
        body = await request.json()
    except Exception as exc:
        raise api.ValidationError("body must be valid JSON") from exc
    if not isinstance(body, dict):
        raise api.ValidationError("body must be a JSON object")
    return body


def _endpoint(
    handler: Callable[[web.Request], Awaitable[web.StreamResponse]], *, mutation: bool = False
) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
    async def wrapped(request: web.Request) -> web.StreamResponse:
        try:
            if mutation:
                _same_origin(request)
            return await handler(request)
        except api.ScheduleActionConflict as exc:
            return _json({"error": str(exc)}, status=409)
        except api.ValidationError as exc:
            return _json({"error": str(exc)}, status=400)
        except PermissionError as exc:
            # The commander write guards (store.py) raise PermissionError, not
            # ValidationError, since they are enforced below the API layer too
            # (direct store callers, migrations) and not only here.
            return _json({"error": str(exc)}, status=400)

    return wrapped


async def get_overview(request: web.Request) -> web.StreamResponse:
    manager = _manager(request)
    return await _json_off(api.overview, request.app["console.gateway"], manager.store)


async def get_architecture(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.architecture, request.app["console.gateway"], _manager(request).store)


async def get_results(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.results, request.app["console.gateway"], _manager(request).store)


async def get_home(request: web.Request) -> web.StreamResponse:
    manager = _manager(request)
    return await _json_off(api.home, request.app["console.gateway"], manager.store)


async def get_people(request: web.Request) -> web.StreamResponse:
    store = _manager(request).store
    return await _json_off(lambda: {
        "people": api.people(store),
        "count": api.people_count(store),
        "last_sync": api.people_last_sync(store),
    })


async def post_people(request: web.Request) -> web.StreamResponse:
    return _json(api.upsert_person(_manager(request).store, await _payload(request)))


async def post_people_delete(request: web.Request) -> web.StreamResponse:
    return _json(api.delete_person(_manager(request).store, await _payload(request)))


async def post_people_sync(request: web.Request) -> web.StreamResponse:
    gateway = request.app["console.gateway"]
    client = getattr(gateway, "inkbox_directory_client", None)
    if client is None:
        return _json({"error": "no Inkbox directory client configured"}, status=503)
    import asyncio

    # api.people_sync pages Inkbox's SDK synchronously (blocking HTTP calls);
    # run the whole thing off the event loop so one sync can't stall every other
    # console request (or webhook delivery) for its duration.
    result = await asyncio.to_thread(api.people_sync, _manager(request).store, client)
    return _json(result)


# -- the assistant's own picture ---------------------------------------------
_AVATAR_TTL = 3600.0
_avatar_cache: Dict[str, Any] = {"at": 0.0, "body": b"", "type": "", "miss": 0.0}


async def get_avatar(request: web.Request) -> web.StreamResponse:
    """Blatbot's profile picture, fetched from its Inkbox identity and held for an hour,
    so the console shows the real one without keeping a copy of its own."""
    now = time.time()
    missed_lately = not _avatar_cache["body"] and now - _avatar_cache["miss"] < 300
    if (not _avatar_cache["body"] or now - _avatar_cache["at"] > _AVATAR_TTL) and not missed_lately:
        cfg = request.app["console.gateway"].cfg
        base = str(getattr(cfg, "base_url", "") or "https://inkbox.ai").rstrip("/")
        url = f"{base}/api/v1/identities/{cfg.identity}/avatar"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                async with session.get(url, headers={"X-API-Key": cfg.api_key}) as upstream:
                    if upstream.status == 200:
                        _avatar_cache.update(at=now, body=await upstream.read(),
                                             type=upstream.headers.get("Content-Type", "image/jpeg"))
        except Exception:
            pass
        if not _avatar_cache["body"]:
            _avatar_cache["miss"] = now
    if not _avatar_cache["body"]:
        # A bot with no picture still answers: a neutral generated stand-in (a plain person shape on a
        # soft disc, no logo and no letters), so the console's request never fails.
        return web.Response(body=_STAND_IN_AVATAR.encode("utf-8"), content_type="image/svg+xml",
                            headers={"Cache-Control": "private, max-age=300"})
    return web.Response(body=_avatar_cache["body"], content_type=_avatar_cache["type"].split(";")[0],
                        headers={"Cache-Control": "private, max-age=3600"})


_STAND_IN_AVATAR = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">'
    '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#3b3f73"/>'
    '<stop offset="1" stop-color="#23264a"/></linearGradient></defs>'
    '<rect width="128" height="128" fill="url(#g)"/><circle cx="64" cy="50" r="20" fill="#b9bdf0" fill-opacity=".85"/>'
    '<path d="M24 118c3-26 20-40 40-40s37 14 40 40z" fill="#b9bdf0" fill-opacity=".85"/></svg>')


async def get_media(request: web.Request) -> web.StreamResponse:
    """One kept photo for the thread's thumbnail: only an image the file store holds, found by the short
    handle on the message's photo mark. A file whose chat or name may concern patient data is never served
    (403, the console shows a lock); a photo that is not kept is 404 (the console shows a neutral photo mark)."""
    try:
        store = _manager(request).store
    except Exception:  # noqa: BLE001
        store = None
    found = api.media_lookup(request.query.get("ref", ""), store)
    if found.get("phi"):
        return _json({"error": "withheld"}, status=403)
    if not found.get("path"):
        raise web.HTTPNotFound()
    return web.FileResponse(found["path"], headers={"Content-Type": found["mime"],
                                                    "Cache-Control": "private, max-age=86400"})


async def post_task_rename(request: web.Request) -> web.StreamResponse:
    return _json(api.rename_task(_manager(request).store, await _payload(request)))


async def post_task_create(request: web.Request) -> web.StreamResponse:
    return _json(api.create_task(_manager(request), await _payload(request)))


async def post_task_state(request: web.Request) -> web.StreamResponse:
    return _json(await api.set_task_state(_manager(request), await _payload(request)))


async def get_task_read(request: web.Request) -> web.StreamResponse:
    """?task=<T number or words>: that task as a run reads it; without it the open list (?workstream= for one list)."""
    q = request.query
    return _json(await api.read_task(_manager(request), q.get("task", ""), q.get("workstream", "")))


async def post_task_update(request: web.Request) -> web.StreamResponse:
    return _json(await api.update_task(_manager(request), await _payload(request)))


async def post_task_meta(request: web.Request) -> web.StreamResponse:
    return _json(api.set_task_meta(_manager(request).store, await _payload(request)))


async def get_page_preview(request: web.Request) -> web.StreamResponse:
    """One published page's own document, for the small preview the console draws beside it.
    It is shown in a sandboxed frame: no script, no network, no images, only the page's own style."""
    from ..gate import pages as pages_mod
    doc = pages_mod.load_page(request.match_info.get("token", ""))
    if doc is None:
        raise web.HTTPNotFound()
    return web.Response(text=doc, content_type="text/html", charset="utf-8", headers={
        "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"})


# -- person directory endpoints ---------------------------------------------
async def get_people_directory(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.people_directory, _manager(request).store)


async def post_people_create(request: web.Request) -> web.StreamResponse:
    return _json(api.create_person_endpoint(_manager(request).store, await _payload(request)))


async def post_people_update(request: web.Request) -> web.StreamResponse:
    return _json(api.update_person_endpoint(_manager(request).store, await _payload(request)))


async def post_people_remove(request: web.Request) -> web.StreamResponse:
    return _json(api.remove_person_endpoint(_manager(request).store, await _payload(request)))


async def post_people_contact_add(request: web.Request) -> web.StreamResponse:
    return _json(api.add_contact_endpoint(_manager(request).store, await _payload(request)))


async def post_people_contact_remove(request: web.Request) -> web.StreamResponse:
    return _json(api.remove_contact_endpoint(_manager(request).store, await _payload(request)))


async def post_people_contact_move(request: web.Request) -> web.StreamResponse:
    return _json(api.move_contact_endpoint(_manager(request).store, await _payload(request)))


async def post_people_contact_update(request: web.Request) -> web.StreamResponse:
    result = api.update_contact_endpoint(_manager(request).store, await _payload(request))
    return _json(result, status=409 if result.get("conflict") else 200)


async def post_people_link(request: web.Request) -> web.StreamResponse:
    return _json(api.link_people_endpoint(_manager(request).store, await _payload(request)))


async def get_people_review(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.people_review, _manager(request).store)


async def post_people_review_link(request: web.Request) -> web.StreamResponse:
    return _json(api.people_review_link(_manager(request).store, await _payload(request)))


async def post_people_review_dismiss(request: web.Request) -> web.StreamResponse:
    return _json(api.people_review_dismiss(_manager(request).store, await _payload(request)))


async def get_roles(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.roles, _manager(request).store)


async def post_roles(request: web.Request) -> web.StreamResponse:
    return _json(api.upsert_role(_manager(request).store, await _payload(request)))


async def post_roles_delete(request: web.Request) -> web.StreamResponse:
    return _json(api.delete_role(_manager(request).store, await _payload(request)))


async def post_roles_rename(request: web.Request) -> web.StreamResponse:
    return _json(api.rename_role_endpoint(_manager(request).store, await _payload(request)))


async def post_roles_members_add(request: web.Request) -> web.StreamResponse:
    return _json(api.add_role_member(_manager(request).store, await _payload(request)))


async def post_roles_members_remove(request: web.Request) -> web.StreamResponse:
    return _json(api.remove_role_member(_manager(request).store, await _payload(request)))


async def post_roles_scopes_add(request: web.Request) -> web.StreamResponse:
    return _json(api.add_role_scope(_manager(request).store, await _payload(request)))


async def post_roles_scopes_remove(request: web.Request) -> web.StreamResponse:
    return _json(api.remove_role_scope(_manager(request).store, await _payload(request)))


async def post_roles_chats_bind(request: web.Request) -> web.StreamResponse:
    return _json(api.bind_role_chat(_manager(request).store, await _payload(request)))


async def post_roles_chats_unbind(request: web.Request) -> web.StreamResponse:
    return _json(api.unbind_role_chat(_manager(request).store, await _payload(request)))


async def get_roles_summary(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.roles_summary, _manager(request).store)


async def post_roles_set_level(request: web.Request) -> web.StreamResponse:
    return _json(api.roles_set_level(_manager(request).store, await _payload(request)))


async def post_roles_set_send(request: web.Request) -> web.StreamResponse:
    return _json(api.roles_set_send(_manager(request).store, await _payload(request)))


async def post_roles_set_notes(request: web.Request) -> web.StreamResponse:
    return _json(api.roles_set_notes(_manager(request).store, await _payload(request)))


async def post_roles_set_memory(request: web.Request) -> web.StreamResponse:
    return _json(api.roles_set_memory(_manager(request).store, await _payload(request)))


async def get_knowledge(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.knowledge_access, _manager(request).store)


async def get_roles_who_can(request: web.Request) -> web.StreamResponse:
    q = request.query.get("q", "")
    return await _json_off(api.roles_who_can, _manager(request).store, q)


async def get_roles_delete_preview(request: web.Request) -> web.StreamResponse:
    role = request.query.get("role", "")
    return await _json_off(api.roles_delete_preview, _manager(request).store, role)


async def get_scopes(request: web.Request) -> web.StreamResponse:
    store = _manager(request).store
    return await _json_off(api.scopes, store)


async def get_scopes_breakdown(request: web.Request) -> web.StreamResponse:
    store = _manager(request).store
    return await _json_off(api.scopes_breakdown, store)


async def get_requests(request: web.Request) -> web.StreamResponse:
    return _json(await api.requests_view(_manager(request), request.query.get("state", "")))


async def post_request_decision(request: web.Request) -> web.StreamResponse:
    result = await api.answer_request(_manager(request), await _payload(request))
    # 202: his answer is being carried out; the request's final state follows on the console's events.
    return _json(result, status=(202 if result.get("in_progress") else 200) if result.get("ok") else 409)


async def post_request_retry(request: web.Request) -> web.StreamResponse:
    result = await api.retry_request_endpoint(_manager(request), await _payload(request))
    return _json(result)


async def post_request_dismiss(request: web.Request) -> web.StreamResponse:
    result = await api.dismiss_request_endpoint(_manager(request), await _payload(request))
    return _json(result)


async def get_tasks(request: web.Request) -> web.StreamResponse:
    started_from = "".join(c for c in request.query.get("from", "") if c.isalnum())[:32]
    return await _json_off(api.tasks, _manager(request).store, started_from)


async def get_schedules(request: web.Request) -> web.StreamResponse:
    manager = _manager(request)
    return await _json_off(api.schedule_list, manager.store, manager.schedules)


async def get_schedule_runs(request: web.Request) -> web.StreamResponse:
    try:
        schedule_id = int(request.match_info["id"])
    except (KeyError, ValueError):
        raise api.ValidationError("schedule id must be an integer") from None
    result = await _off(api.schedule_runs_view, _manager(request).store, schedule_id)
    return _json(result) if result is not None else _json({"error": f"no schedule {schedule_id}"}, status=404)


async def post_schedules(request: web.Request) -> web.StreamResponse:
    return _json(await api.create_schedule(_manager(request), await _payload(request)))


async def post_schedules_edit(request: web.Request) -> web.StreamResponse:
    return _json(await api.edit_schedule(_manager(request), await _payload(request)))


async def post_schedules_action(request: web.Request) -> web.StreamResponse:
    return _json(await api.schedule_action(_manager(request), await _payload(request)))


async def post_schedules_approve(request: web.Request) -> web.StreamResponse:
    return _json(await api.approve_schedule(_manager(request), await _payload(request)))


async def get_schedule_repair(request: web.Request) -> web.StreamResponse:
    try:
        schedule_id = int(request.match_info["id"])
    except (KeyError, ValueError):
        raise api.ValidationError("schedule id must be an integer") from None
    result = await _off(api.schedule_repair_plan, _manager(request), schedule_id)
    return _json(result) if result is not None else _json({"error": f"no schedule {schedule_id}"}, status=404)


async def post_schedules_repair(request: web.Request) -> web.StreamResponse:
    return _json(await api.schedule_repair_apply(_manager(request), await _payload(request)))


async def post_schedules_global(request: web.Request) -> web.StreamResponse:
    return _json(api.schedules_global(_manager(request), await _payload(request)))


async def get_task(request: web.Request) -> web.StreamResponse:
    try:
        task_id = int(request.match_info["id"])
    except (KeyError, ValueError):
        raise api.ValidationError("task id must be an integer") from None
    row = await _off(api.task, _manager(request).store, task_id)
    return _json(row) if row else _json({"error": f"no task {task_id}"}, status=404)


async def get_waits(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.waits, _manager(request).store, str(request.query.get("ref") or ""))


async def post_wait(request: web.Request) -> web.StreamResponse:
    return _json(api.set_wait(_manager(request).store, await _payload(request)))


async def post_wait_clear(request: web.Request) -> web.StreamResponse:
    return _json(api.clear_wait(_manager(request).store, await _payload(request)))


async def get_workstreams(request: web.Request) -> web.StreamResponse:
    from . import workstreams
    manual_only = request.query.get("manual") in ("1", "true")
    return await _json_off(workstreams.listing, _manager(request).store, manual_only)


async def get_workstream(request: web.Request) -> web.StreamResponse:
    from . import workstreams
    name = str(request.query.get("name") or "").strip()
    if not name:
        raise api.ValidationError("name the workstream")
    started_from = "".join(c for c in request.query.get("from", "") if c.isalnum())[:32]
    row = await _off(workstreams.thread, _manager(request).store, name, started_from)
    return _json(row) if row else _json({"error": "no such workstream"}, status=404)


async def post_workstream_rename(request: web.Request) -> web.StreamResponse:
    from . import workstreams
    return _json(workstreams.rename(_manager(request).store, await _payload(request)))


async def post_workstream_move(request: web.Request) -> web.StreamResponse:
    from . import workstreams
    return _json(workstreams.move(_manager(request).store, await _payload(request)))


async def get_approvals_ledger(request: web.Request) -> web.StreamResponse:
    from . import approvalsledger
    try:
        limit = int(request.query.get("limit") or 200)
    except ValueError:
        limit = 200
    return await _json_off(approvalsledger.ledger, _manager(request).store, limit)


async def get_proofs_open(request: web.Request) -> web.StreamResponse:
    from . import proofs
    return await _json_off(proofs.open_view, _manager(request).store)


async def get_proof_picture(request: web.Request) -> web.StreamResponse:
    """One kept picture or clip of a proof, for its card's thumbnail (served the way get_media serves a photo: a
    proof whose words may concern patient data is never served, 403; an unknown one is 404)."""
    from . import proofs
    found = proofs.picture(_manager(request).store, request.query.get("key", ""), request.query.get("n", ""))
    if found.get("phi"):
        return _json({"error": "withheld"}, status=403)
    if not found.get("path"):
        raise web.HTTPNotFound()
    return web.FileResponse(found["path"], headers={"Content-Type": found["mime"],
                                                    "Cache-Control": "private, max-age=86400"})


async def post_proof_review(request: web.Request) -> web.StreamResponse:
    """His Approve, Disapprove or Comment on a proof, pressed in the console (console/proofs.py). 409 when the proof
    already stands where the press would put it (the line says where, in the words a Telegram tap gets)."""
    from . import proofs
    try:
        result = await proofs.review(_manager(request), await _payload(request))
    except proofs.Invalid as exc:
        raise api.ValidationError(str(exc)) from None
    return _json(result, status=200 if result.get("ok") else 409)


async def post_workstream_create(request: web.Request) -> web.StreamResponse:
    from . import workstreams
    return _json(workstreams.create(_manager(request).store, await _payload(request)))


async def post_workstream_archive(request: web.Request) -> web.StreamResponse:
    from . import workstreams
    return _json(workstreams.archive(_manager(request).store, await _payload(request)))


async def get_todos(request: web.Request) -> web.StreamResponse:
    from . import todos
    store = _manager(request).store
    name = request.query.get("workstream")
    if name is None:
        return await _json_off(todos.listing, store)
    closed = str(request.query.get("closed") or "") in ("1", "true")
    return await _json_off(lambda: todos.workstream(store, str(name), closed=closed))


async def post_todo_done(request: web.Request) -> web.StreamResponse:
    from . import todos
    return _json(todos.done(_manager(request).store, await _payload(request)))


async def post_todo_meta(request: web.Request) -> web.StreamResponse:
    from . import todos
    return _json(todos.meta(_manager(request).store, await _payload(request)))


async def get_todo_stats(request: web.Request) -> web.StreamResponse:
    from . import todos
    return await _json_off(todos.stats, _manager(request).store)


async def post_todo_add(request: web.Request) -> web.StreamResponse:
    from . import todos
    return _json(await todos.add(_manager(request), await _payload(request)))


async def post_todo_move(request: web.Request) -> web.StreamResponse:
    from . import todos
    return _json(todos.move(_manager(request).store, await _payload(request)))


async def get_health(request: web.Request) -> web.StreamResponse:
    manager = _manager(request)
    return await _json_off(api.health, request.app["console.gateway"], manager.store)


def _limit(request: web.Request, default: int, cap: int) -> int:
    try:
        return max(1, min(cap, int(request.query.get("limit", default))))
    except ValueError:
        raise api.ValidationError("limit must be an integer") from None


async def get_inbox(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.inbox_view, _manager(request).store, _limit(request, 200, 1000))


async def get_outbox(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.outbox_view, _manager(request).store, _limit(request, 200, 1000))


def _ids(request: web.Request, key: str) -> List[int]:
    out: List[int] = []
    for part in str(request.query.get(key, "")).split(","):
        part = part.strip()
        if part:
            if not part.isdigit():
                raise api.ValidationError(f"{key} must be comma separated numbers")
            out.append(int(part))
    return out[: api.MESSAGE_TEXT_CAP]


async def get_message_texts(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.message_texts, _manager(request).store, _ids(request, "in"), _ids(request, "out"))


async def get_suggestions(request: web.Request) -> web.StreamResponse:
    from ..gate import suggestions
    return await _json_off(suggestions.console_view, _manager(request).store, _limit(request, 100, 500))


async def post_suggestions_preview(request: web.Request) -> web.StreamResponse:
    """A dry run of a suggestion pass on the live context: asks the model, records and sends nothing."""
    from ..gate import suggestions
    return _json(await suggestions.preview(_manager(request)))


async def post_not_wanted_undo(request: web.Request) -> web.StreamResponse:
    """Undo one not-wanted mark (gate/notwanted.py): its family is prepared and suggested again. Kept as
    cleared, never deleted."""
    from ..gate import notwanted
    body = await _payload(request)
    try:
        mid = int(body.get("id"))
    except (TypeError, ValueError) as exc:
        raise api.ValidationError("id must be a number") from exc
    store = _manager(request).store
    if not notwanted.clear(store, mark_id=mid, by="console undo"):
        return _json({"error": "no open mark with that id"}, status=404)
    return _json({"ok": True, "not_wanted": notwanted.console_view(store)})


async def post_prepare_preview(request: web.Request) -> web.StreamResponse:
    from ..gate import prepare
    data = await _payload(request)
    source, items = data.get("source"), data.get("items", [])
    if (not isinstance(source, str) or not source.strip() or not isinstance(items, list)
            or len(items) > 100 or any(not isinstance(it, dict) or not isinstance(it.get("key"), str)
                                      or not it["key"] for it in items)
            or len({it["key"] for it in items}) != len(items)):
        raise web.HTTPBadRequest(text="Give a source and a list of items with unique keys.")
    try:
        # Held tool names, arguments and draft text are data to inspect verbatim.
        return web.json_response(await prepare.preview(_manager(request), source, items))
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc


async def get_prepared(request: web.Request) -> web.StreamResponse:
    from . import prepared
    manager = _manager(request)
    return await _json_off(prepared.listing, manager.store, manager, _limit(request, prepared.MAX_ROWS, 300))


async def post_prepared_feed(request: web.Request) -> web.StreamResponse:
    from . import prepared
    return _json(prepared.set_feed(_manager(request).store, await _payload(request)))


async def get_learned(request: web.Request) -> web.StreamResponse:
    from . import prepared
    return await _json_off(prepared.learned_listing, _manager(request).store)


async def post_learned(request: web.Request) -> web.StreamResponse:
    from . import prepared
    return _json(prepared.learned_add(_manager(request).store, await _payload(request)))


async def post_learned_edit(request: web.Request) -> web.StreamResponse:
    from . import prepared
    return _json(prepared.learned_edit(_manager(request).store, await _payload(request)))


async def post_learned_retire(request: web.Request) -> web.StreamResponse:
    from . import prepared
    return _json(prepared.learned_retire(_manager(request).store, await _payload(request)))


async def post_prepared_post(request: web.Request) -> web.StreamResponse:
    from . import prepared
    return web.json_response(await prepared.queue_post(_manager(request), await _payload(request)))


async def get_goals(request: web.Request) -> web.StreamResponse:
    """Goals with progress, recent events and linked requests (gate/goals.py)."""
    from ..gate import goals
    return await _json_off(goals.console_view, _manager(request).store, _limit(request, 100, 300), display=False)


async def post_goals(request: web.Request) -> web.StreamResponse:
    from ..gate import goals
    try:
        return web.json_response(goals.console_create(_manager(request).store, await _payload(request)))
    except ValueError as exc:
        raise api.ValidationError(str(exc)) from exc


async def post_goals_update(request: web.Request) -> web.StreamResponse:
    from ..gate import goals
    data = await _payload(request)
    if not str(data.get("id") or "").isdigit():
        raise api.ValidationError("give the goal id")
    try:
        return web.json_response(await goals.change(_manager(request), int(data["id"]), data.get("changes") or {}))
    except ValueError as exc:
        raise api.ValidationError(str(exc)) from exc


async def post_goals_settings(request: web.Request) -> web.StreamResponse:
    from ..gate import goals
    try:
        return web.json_response(goals.console_settings(_manager(request).store, await _payload(request)))
    except ValueError as exc:
        raise api.ValidationError(str(exc)) from exc


async def post_goals_proposals_preview(request: web.Request) -> web.StreamResponse:
    """A dry run of the standing-goal proposals from real memory: records and sends nothing."""
    from ..gate import goals
    out = await goals.think_proposals(_manager(request))
    return web.json_response({k: v for k, v in out.items() if k != "context"})


async def post_goals_heartbeat(request: web.Request) -> web.StreamResponse:
    """Run one heartbeat now, over every open goal or one (goal_id). The same path as the timer."""
    from ..gate import goalbeat
    data = await _payload(request)
    only = int(data["goal_id"]) if str(data.get("goal_id") or "").isdigit() else None
    return web.json_response(await goalbeat.beat(_manager(request), only=only, force=bool(data.get("force"))))


async def post_goals_fire(request: web.Request) -> web.StreamResponse:
    """The owner starts work on a goal, or on one of its steps, now: one press, written to the event inbox as the
    goal's own event and carried out there once (gate/goaldrive.py). Body: {"goal_id", "step"?, "text"?, "press"}."""
    from ..gate import goaldrive
    try:
        return web.json_response(await goaldrive.take(_manager(request), await _payload(request)))
    except goaldrive.PressError as exc:
        raise api.ValidationError(str(exc)) from exc


async def get_goals_talk(request: web.Request) -> web.StreamResponse:
    """A goal's conversation in the console (gate/goaldrive.py thread): his messages from its message box and the
    replies to them, oldest first. Query: goal_id."""
    from ..gate import goaldrive
    raw = request.query.get("goal_id", "")
    if not raw.isdigit():
        raise api.ValidationError("give the goal")
    store = _manager(request).store
    return await _json_off(lambda: {"messages": goaldrive.thread(store, int(raw))}, display=False)


async def get_always_rules(request: web.Request) -> web.StreamResponse:
    """The steps the owner said to always allow (alwaysrules.py), newest last."""
    from ..gate import alwaysrules
    store = _manager(request).store
    return await _json_off(lambda: {"rules": alwaysrules.rules(store)}, display=False)


async def post_always_rules_remove(request: web.Request) -> web.StreamResponse:
    """Take one Always rule back: that step is asked about again."""
    from ..gate import alwaysrules
    data = await _payload(request)
    raw = str(data.get("id") or "")
    if raw.startswith(alwaysrules.OVERRIDE_ID):
        rid: Any = raw
    else:
        try:
            rid = int(data.get("id"))
        except (TypeError, ValueError):
            raise api.ValidationError("id is required")
    gone = alwaysrules.remove(_manager(request).store, rid)
    if gone is None:
        raise api.ValidationError("no such rule")
    return web.json_response({"removed": gone, "rules": alwaysrules.rules(_manager(request).store)})


def _tool_table_call(fn: Callable[..., Dict[str, Any]], *args: Any) -> web.Response:
    from . import tools as tooltable
    try:
        return web.json_response(fn(*args))
    except tooltable.ToolTableError as exc:
        raise api.ValidationError(str(exc)) from exc


async def get_tools(request: web.Request) -> web.StreamResponse:
    """Every tool with its class, argument rules, who set it and when, and the permission that applies now and why."""
    from . import tools as tooltable
    q = request.rel_url.query
    store = _manager(request).store
    return await _off(_tool_table_call, lambda: tooltable.table(
        store, tool=str(q.get("tool") or ""), cls=str(q.get("class") or ""),
        unclassified_only=str(q.get("unclassified") or "").lower() in ("1", "true", "yes")))


async def get_tool_changes(request: web.Request) -> web.StreamResponse:
    from . import tools as tooltable
    limit = str(request.rel_url.query.get("limit") or "200")
    return await _off(_tool_table_call, tooltable.changes, _manager(request).store, int(limit) if limit.isdigit() else 200)


async def post_tool_class(request: web.Request) -> web.StreamResponse:
    from . import tools as tooltable
    return _tool_table_call(tooltable.set_class, _manager(request).store, await _payload(request))


async def post_tool_class_remove(request: web.Request) -> web.StreamResponse:
    from . import tools as tooltable
    return _tool_table_call(tooltable.remove_class, _manager(request).store, await _payload(request))


async def post_tool_permission(request: web.Request) -> web.StreamResponse:
    from . import tools as tooltable
    return _tool_table_call(tooltable.set_permission, _manager(request).store, await _payload(request))


async def post_tool_override(request: web.Request) -> web.StreamResponse:
    from . import tools as tooltable
    return _tool_table_call(tooltable.set_override, _manager(request).store, await _payload(request))


async def get_meeting_links(request: web.Request) -> web.StreamResponse:
    """The meeting-link reminders the running loop has scheduled (times and providers only)."""
    return web.json_response(_manager(request).meetlinks.report())


async def post_meeting_links_preview(request: web.Request) -> web.StreamResponse:
    """A dry run of the meeting-link reminders: reads his calendars now and returns how many upcoming
    meetings will get a link and the exact message for the next one. Records and sends nothing."""
    from ..gate import meetlinks
    data = await _payload(request)
    days = float(data.get("days") or 7)
    return web.json_response(await meetlinks.dry_run(_manager(request), days=max(0.1, min(days, 30))))


async def post_run_dry(request: web.Request) -> web.StreamResponse:
    """A chat-style run through the real run path with nothing recorded and nothing sent
    (gate/dryrun.py): what it called, what each browser-profile call returned and how long it took."""
    from ..gate import dryrun
    data = await _payload(request)
    scopes = [str(s) for s in (data.get("scopes") or []) if str(s).strip()]
    try:
        out = await dryrun.chat_run(_manager(request), str(data.get("prompt") or ""), scopes,
                                    model=str(data.get("model") or ""))
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response(out)


async def post_owner_message(request: web.Request) -> web.StreamResponse:
    """The owner types in the console: the message goes in as his own, through the same inbox and the same
    run path as a message of his on Telegram (gate/consolechat.py). Body: {"text", "client_id",
    "workstream"?, "task"?}."""
    from ..gate import consolechat
    body = await _payload(request)
    try:
        out = await consolechat.submit(request.app["console.gateway"], _manager(request), body)
    except ValueError as exc:
        return _json({"ok": False, "error": str(exc)}, status=400)
    return _json(out)


async def post_code_change(request: web.Request) -> web.StreamResponse:
    """The owner starts a code change from the dashboard: the coding agent opens a PR and the
    merge comes to him as an ordinary "#N yes" ask (gate/codework.py)."""
    from ..gate import codework
    body = await _payload(request)
    return _json(await codework.start_from_owner(_manager(request), str(body.get("repo") or ""),
                                                 str(body.get("change") or "")))


async def post_code_handoff_preview(request: web.Request) -> web.StreamResponse:
    """A dry run of carrying a code request's finding on as a held data change (gate/handoff.py):
    the routes found, the one write the preparing run would hold, and its card. Records and sends
    nothing. Body: {"request": N, "finding": "...", "where": "..."} (finding defaults to the one
    on record)."""
    from ..gate import handoff
    body = await _payload(request)
    try:
        out = await handoff.preview(_manager(request), int(body.get("request") or 0),
                                    finding=str(body.get("finding") or ""), where=str(body.get("where") or ""),
                                    repo=str(body.get("repo") or ""), change=str(body.get("change") or ""),
                                    detail=str(body.get("detail") or ""))
    except ValueError as exc:
        return _json({"ok": False, "error": str(exc)}, status=400)
    return _json({"ok": True, **out})


async def post_code_handoff(request: web.Request) -> web.StreamResponse:
    """Carry a code request's finding on for real: the same hand-off a coding run makes when it
    finds the change is data. The one write is held and the owner gets its card; nothing is changed.
    Once per request."""
    from ..gate import handoff
    body = await _payload(request)
    manager = _manager(request)
    req = manager.store.get_request(int(body.get("request") or 0))
    code = ((req.status or {}).get("code") or {}) if req is not None else {}
    finding = str(body.get("finding") or code.get("finding") or "")
    slug = str(body.get("repo") or code.get("repo") or "")
    change = str(body.get("change") or code.get("change") or (req.summary if req is not None else "") or "")
    if req is None or not finding or not slug:
        return _json({"ok": False, "error": "need a request with a repo and a finding"}, status=400)
    where = str(body.get("where") or code.get("where") or "") or handoff.where_from(finding)
    handoff.record(manager.store, slug, change, where=where, evidence=[req.id])
    rid = await handoff.begin(manager, req, slug, change, finding=finding, where=where,
                              detail=str(body.get("detail") or ""))
    return _json({"ok": rid is not None, "handoff": rid, "error": "" if rid else "already handed off"})


async def get_followups(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.followups_view, _manager(request).store, _limit(request, 100, 1000))


async def get_memory(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.memory_view, request.app["console.gateway"], _manager(request).store)


def _named(request: web.Request, fn):
    """A graph read with its names as the console draws them (api.graph_names): a phone number is the name the
    store knows for it, never the number. A bot with no store yet leaves the names as they are."""
    try:
        store = _manager(request).store
    except Exception:  # noqa: BLE001
        return fn

    def run(*args):
        return api.graph_names(store, fn(*args))
    return run


async def _graph_call(fn, *args) -> web.StreamResponse:
    """The memory graph, read-only. A bot with no graph, or a graph that does not answer, is a
    503 the view shows as empty; an unknown entity is a 404."""
    import asyncio
    from . import memgraph
    if not memgraph.available():
        return web.json_response({"error": "no graph", "available": False}, status=503)
    try:
        return web.json_response(await asyncio.to_thread(fn, *args))
    except KeyError:
        return web.json_response({"error": "no such entity"}, status=404)
    except memgraph.GraphError as exc:
        return web.json_response({"error": str(exc), "available": True}, status=503)


def _graph_reader(request: web.Request):
    """The reader a graph read names (as_kind, as_id) as their memory groups (brainperm.reader_groups); None
    for the owner's own view. A reader that cannot be resolved reads nothing."""
    if not request.query.get("as_kind"):
        return None
    from . import brainperm
    try:
        return brainperm.reader_groups(_manager(request).store, dict(request.query))
    except Exception:  # noqa: BLE001
        return []


async def get_memory_graph(request: web.Request) -> web.StreamResponse:
    from . import brainperm, memgraph
    center = request.query.get("center")
    groups = _graph_reader(request)
    if groups is not None:
        # One reader's graph: only the entities and facts that reader may read (brainperm.graph_as).
        if center:
            run = _named(request, lambda c, n: brainperm.graph_as(groups, memgraph.neighbours(c, n), center=c))
            return await _graph_call(run, center, _limit(request, memgraph.NEIGHBOUR_LIMIT, 100))
        run = _named(request, lambda n: brainperm.graph_as(groups, memgraph.overview(n)))
        return await _graph_call(run, _limit(request, memgraph.DEFAULT_NODES, memgraph.MAX_NODES))
    if center:
        return await _graph_call(_named(request, memgraph.neighbours), center, _limit(request, memgraph.NEIGHBOUR_LIMIT, 100))
    return await _graph_call(_named(request, memgraph.overview), _limit(request, memgraph.DEFAULT_NODES, memgraph.MAX_NODES))


async def get_memory_graph_search(request: web.Request) -> web.StreamResponse:
    from . import brainperm, memgraph
    groups = _graph_reader(request)
    if groups is not None:
        return await _graph_call(_named(request, lambda q: brainperm.graph_search_as(groups, memgraph.search(q))),
                                 request.query.get("q", ""))
    return await _graph_call(_named(request, memgraph.search), request.query.get("q", ""))


async def get_memory_graph_facts(request: web.Request) -> web.StreamResponse:
    from . import brainperm, memgraph
    store = _manager(request).store
    named = _named(request, memgraph.facts)
    groups = _graph_reader(request)

    def run(node_id: str, limit: int):
        # Each fact with its access mark and who can read it (brainperm.annotate_facts, the gate's own rules); with a
        # reader named, only the facts that reader may read.
        view = named(node_id, limit)
        if groups is not None:
            view = brainperm.facts_as(groups, view)
        return brainperm.annotate_facts(store, view)
    return await _graph_call(run, request.query.get("id", ""), _limit(request, memgraph.MAX_FACTS, 400))


# ---- who can read the brain (console/brainperm.py), read-only ----------------------------------------------------
async def get_memory_readers(request: web.Request) -> web.StreamResponse:
    from . import brainperm
    return await _brain_call(brainperm.readers_view, _manager(request).store)


async def get_memory_viewas(request: web.Request) -> web.StreamResponse:
    from . import brainperm
    return await _brain_call(brainperm.view_as, _manager(request).store, dict(request.query))


# ---- control over who can read the brain (console/brainperm.py, gate/brainoverrides.py) ----------------------
async def post_memory_access_set(request: web.Request) -> web.StreamResponse:
    from . import brainperm
    return await _brain_call(brainperm.set_access, _manager(request).store, await _payload(request))


async def post_memory_access_forget(request: web.Request) -> web.StreamResponse:
    from . import brainperm
    return await _brain_call(brainperm.forget, _manager(request).store, await _payload(request))


async def get_memory_access_changes(request: web.Request) -> web.StreamResponse:
    from . import brainperm
    return await _brain_call(brainperm.changes, _manager(request).store, dict(request.query))


async def post_memory_access_undo(request: web.Request) -> web.StreamResponse:
    from . import brainperm
    return await _brain_call(brainperm.undo, _manager(request).store, await _payload(request))


async def get_memory_grants(request: web.Request) -> web.StreamResponse:
    from . import brainperm
    return await _brain_call(brainperm.grants_view, _manager(request).store, dict(request.query))


async def post_memory_grants_preview(request: web.Request) -> web.StreamResponse:
    from . import brainperm
    return await _brain_call(brainperm.grants_preview, _manager(request).store, await _payload(request))


async def get_memory_fact_history(request: web.Request) -> web.StreamResponse:
    from . import brainperm
    return await _brain_call(brainperm.fact_history_view, _manager(request).store, dict(request.query))


async def get_memory_entity(request: web.Request) -> web.StreamResponse:
    from . import brainperm
    return await _brain_call(brainperm.entity_view, _manager(request).store, dict(request.query))


async def get_memory_reads(request: web.Request) -> web.StreamResponse:
    from . import brainperm
    return await _brain_call(brainperm.reads_view, _manager(request).store, dict(request.query))


async def post_memory_grants_apply(request: web.Request) -> web.StreamResponse:
    from . import brainperm
    return await _brain_call(brainperm.grants_apply, _manager(request).store, await _payload(request))


# ---- the brain's episodes and files (console/brain.py), read-only --------------------------------------------------
async def _brain_call(fn, *args) -> web.StreamResponse:
    import asyncio
    return _json(await asyncio.to_thread(fn, *args))


async def get_memory_episodes(request: web.Request) -> web.StreamResponse:
    from . import brain
    return await _brain_call(brain.episodes, _manager(request).store, dict(request.query))


async def get_memory_episode(request: web.Request) -> web.StreamResponse:
    import asyncio
    from ..gate import mempointer
    from . import brain
    mempointer.register_loop(asyncio.get_running_loop())   # an episode's original is read through the gateway's connections
    found = await asyncio.to_thread(brain.episode, _manager(request).store, request.query.get("ref", ""), dict(request.query))
    if found is None:
        return _json({"error": "no such episode"}, status=404)
    return _json(found)


async def get_memory_brain_facets(request: web.Request) -> web.StreamResponse:
    from . import brain
    return await _brain_call(brain.facets, _manager(request).store)


async def get_memory_files(request: web.Request) -> web.StreamResponse:
    from . import brain
    return await _brain_call(brain.files, _manager(request).store, dict(request.query))


async def get_memory_file(request: web.Request) -> web.StreamResponse:
    """One kept file by its handle: only a file the store's own index holds, never a path from the request.
    A file that may concern patient data is never served (403); an unknown handle is 404."""
    from . import brain
    _manager(request)
    state, found = brain.file_to_serve(request.query.get("ref", ""), request.query.get("download", "") in ("1", "true"))
    if state == "withheld":
        return _json({"error": "withheld"}, status=403)
    if state != "ok":
        return _json({"error": "no such file"}, status=404)
    return web.FileResponse(found["path"], headers=found["headers"])


# ---- dreams (gate/dream.py): the nightly memory review, its changes, undo and start ----------------
def _int_field(body: Dict[str, Any], name: str) -> int:
    try:
        return int(body.get(name))
    except (TypeError, ValueError):
        raise api.ValidationError(f"{name} must be an integer") from None


def _days(body: Dict[str, Any]) -> Any:
    if body.get("days") in (None, ""):
        return None
    try:
        days = float(body["days"])
    except (TypeError, ValueError):
        raise api.ValidationError("days must be a number") from None
    if not 0 < days <= 30:
        raise api.ValidationError("days must be between 0 and 30")
    return days


async def get_dreams(request: web.Request) -> web.StreamResponse:
    from ..gate import dream
    return await _json_off(dream.console_view, _manager(request).store, _limit(request, 30, 200), display=False)


async def get_dream_changes(request: web.Request) -> web.StreamResponse:
    from ..gate import dream
    try:
        did = int(request.query.get("id", ""))
    except ValueError:
        raise api.ValidationError("id must be an integer") from None
    try:
        return web.json_response(dream.console_changes(_manager(request).store, did))
    except KeyError:
        return web.json_response({"error": "no such dream"}, status=404)


async def _dream_change(request: web.Request, fn) -> web.StreamResponse:
    import asyncio
    body = await _payload(request)
    out = await asyncio.to_thread(fn, _manager(request).store, _int_field(body, "change"))
    return web.json_response(out, status=200 if out.get("ok") else 409)


async def post_dream_undo(request: web.Request) -> web.StreamResponse:
    from ..gate import dream
    return await _dream_change(request, dream.undo_change)


async def post_dream_apply(request: web.Request) -> web.StreamResponse:
    from ..gate import dream
    return await _dream_change(request, dream.apply_change)


async def post_dream_dismiss(request: web.Request) -> web.StreamResponse:
    from ..gate import dream
    return await _dream_change(request, dream.dismiss_change)


async def post_dream_start(request: web.Request) -> web.StreamResponse:
    from ..gate import dream
    body = await _payload(request)
    out = await dream.start_now(_manager(request), days=_days(body))
    return web.json_response(out, status=200 if out.get("ok") else 409)


async def post_dream_dry(request: web.Request) -> web.StreamResponse:
    """What a dream would do now: read, think and check, nothing recorded, nothing changed."""
    from ..gate import dream
    body = await _payload(request)
    out = await dream.run(_manager(request), trigger="manual", dry=True, days=_days(body))
    return web.json_response(out, status=200 if out.get("ok") else 503)


async def get_pages(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.pages_view, _limit(request, 200, 1000))


async def get_events(request: web.Request) -> web.StreamResponse:
    _manager(request)
    return await events.event_stream(request)


async def get_settings(request: web.Request) -> web.StreamResponse:
    return await _json_off(api.settings_list, _manager(request).store)


async def post_settings(request: web.Request) -> web.StreamResponse:
    return _json(api.settings_set(_manager(request).store, await _payload(request)))


async def get_groups(request: web.Request) -> web.StreamResponse:
    store = _manager(request).store
    return await _json_off(lambda: {"groups": api.groups_list(store)})


async def post_groups_mode(request: web.Request) -> web.StreamResponse:
    return _json(api.groups_set_mode(_manager(request).store, await _payload(request)))


def register(app: web.Application, gateway: Any) -> None:
    """Mount only the console API and event stream. Page rendering lives in the
    separate blatbot-console frontend repo now."""
    gateway._console_started_at = getattr(gateway, "_console_started_at", time.time())
    app["console.gateway"] = gateway
    # Page rendering (including /console/schedules) lives in the separate blatbot-console
    # frontend repo now; this gateway mounts only the JSON API and the event stream, gated
    # to the tailnet.
    app.middlewares.append(access.tailnet_gate)
    app.middlewares.append(access.cors_gate)
    app.middlewares.append(clean_responses)
    app.router.add_get("/console/api/overview", _endpoint(get_overview))
    app.router.add_get("/console/api/home", _endpoint(get_home))
    app.router.add_get("/console/api/architecture", _endpoint(get_architecture))
    app.router.add_get("/console/api/results", _endpoint(get_results))
    app.router.add_get("/console/api/avatar", _endpoint(get_avatar))
    app.router.add_get("/console/api/media", _endpoint(get_media))
    app.router.add_post("/console/api/tasks/rename", _endpoint(post_task_rename, mutation=True))
    app.router.add_post("/console/api/tasks/meta", _endpoint(post_task_meta, mutation=True))
    app.router.add_post("/console/api/tasks/create", _endpoint(post_task_create, mutation=True))
    app.router.add_post("/console/api/tasks/state", _endpoint(post_task_state, mutation=True))
    app.router.add_post("/console/api/tasks/update", _endpoint(post_task_update, mutation=True))
    app.router.add_get("/console/api/pages/preview/{token}", _endpoint(get_page_preview))
    app.router.add_get("/console/api/people", _endpoint(get_people))
    app.router.add_post("/console/api/people", _endpoint(post_people, mutation=True))
    app.router.add_post("/console/api/people/delete", _endpoint(post_people_delete, mutation=True))
    app.router.add_post("/console/api/people/sync", _endpoint(post_people_sync, mutation=True))
    app.router.add_get("/console/api/people/directory", _endpoint(get_people_directory))
    app.router.add_post("/console/api/people/create", _endpoint(post_people_create, mutation=True))
    app.router.add_post("/console/api/people/update", _endpoint(post_people_update, mutation=True))
    app.router.add_post("/console/api/people/remove", _endpoint(post_people_remove, mutation=True))
    app.router.add_post("/console/api/people/contact/add", _endpoint(post_people_contact_add, mutation=True))
    app.router.add_post("/console/api/people/contact/remove", _endpoint(post_people_contact_remove, mutation=True))
    app.router.add_post("/console/api/people/contact/move", _endpoint(post_people_contact_move, mutation=True))
    app.router.add_post("/console/api/people/contact/update", _endpoint(post_people_contact_update, mutation=True))
    app.router.add_post("/console/api/people/link", _endpoint(post_people_link, mutation=True))
    app.router.add_get("/console/api/people/review", _endpoint(get_people_review))
    app.router.add_post("/console/api/people/review/link", _endpoint(post_people_review_link, mutation=True))
    app.router.add_post("/console/api/people/review/dismiss", _endpoint(post_people_review_dismiss, mutation=True))
    app.router.add_get("/console/api/roles", _endpoint(get_roles))
    app.router.add_post("/console/api/roles", _endpoint(post_roles, mutation=True))
    app.router.add_post("/console/api/roles/delete", _endpoint(post_roles_delete, mutation=True))
    app.router.add_post("/console/api/roles/rename", _endpoint(post_roles_rename, mutation=True))
    app.router.add_post("/console/api/roles/members/add", _endpoint(post_roles_members_add, mutation=True))
    app.router.add_post("/console/api/roles/members/remove", _endpoint(post_roles_members_remove, mutation=True))
    app.router.add_post("/console/api/roles/scopes/add", _endpoint(post_roles_scopes_add, mutation=True))
    app.router.add_post("/console/api/roles/scopes/remove", _endpoint(post_roles_scopes_remove, mutation=True))
    app.router.add_post("/console/api/roles/chats/bind", _endpoint(post_roles_chats_bind, mutation=True))
    app.router.add_post("/console/api/roles/chats/unbind", _endpoint(post_roles_chats_unbind, mutation=True))
    app.router.add_get("/console/api/roles/summary", _endpoint(get_roles_summary))
    app.router.add_post("/console/api/roles/set_level", _endpoint(post_roles_set_level, mutation=True))
    app.router.add_post("/console/api/roles/set_send", _endpoint(post_roles_set_send, mutation=True))
    app.router.add_post("/console/api/roles/set_notes", _endpoint(post_roles_set_notes, mutation=True))
    app.router.add_post("/console/api/roles/set_memory", _endpoint(post_roles_set_memory, mutation=True))
    app.router.add_get("/console/api/knowledge", _endpoint(get_knowledge))
    app.router.add_get("/console/api/roles/who_can", _endpoint(get_roles_who_can))
    app.router.add_get("/console/api/roles/delete_preview", _endpoint(get_roles_delete_preview))
    app.router.add_get("/console/api/scopes", _endpoint(get_scopes))
    app.router.add_get("/console/api/scopes/breakdown", _endpoint(get_scopes_breakdown))
    app.router.add_get("/console/api/requests", _endpoint(get_requests))
    app.router.add_post(
        "/console/api/requests/decide", _endpoint(post_request_decision, mutation=True)
    )
    app.router.add_post(
        "/console/api/requests/retry", _endpoint(post_request_retry, mutation=True)
    )
    app.router.add_post(
        "/console/api/requests/dismiss", _endpoint(post_request_dismiss, mutation=True)
    )
    app.router.add_get("/console/api/tasks", _endpoint(get_tasks))
    app.router.add_get("/console/api/workstreams", _endpoint(get_workstreams))
    app.router.add_get("/console/api/workstreams/thread", _endpoint(get_workstream))
    app.router.add_post("/console/api/workstreams/rename", _endpoint(post_workstream_rename, mutation=True))
    app.router.add_post("/console/api/workstreams/move", _endpoint(post_workstream_move, mutation=True))
    app.router.add_post("/console/api/workstreams/archive", _endpoint(post_workstream_archive, mutation=True))
    app.router.add_post("/console/api/workstreams/create", _endpoint(post_workstream_create, mutation=True))
    app.router.add_get("/console/api/approvals/ledger", _endpoint(get_approvals_ledger))
    app.router.add_get("/console/api/proofs/open", _endpoint(get_proofs_open))
    app.router.add_get("/console/api/proofs/picture", _endpoint(get_proof_picture))
    app.router.add_post("/console/api/proofs/review", _endpoint(post_proof_review, mutation=True))
    from . import proofs
    proofs.listen()                # every change to a proof is told to the page as "proof.changed"
    from . import timerstate
    timerstate.listen()            # a schedule or follow-up that changed: "schedules.changed" / "followups.changed"
    app.router.add_get("/console/api/todos", _endpoint(get_todos))
    app.router.add_post("/console/api/todos/done", _endpoint(post_todo_done, mutation=True))
    app.router.add_post("/console/api/todos/move", _endpoint(post_todo_move, mutation=True))
    app.router.add_post("/console/api/todos/add", _endpoint(post_todo_add, mutation=True))
    app.router.add_post("/console/api/todos/meta", _endpoint(post_todo_meta, mutation=True))
    app.router.add_get("/console/api/todos/stats", _endpoint(get_todo_stats))
    app.router.add_get("/console/api/tasks/read", _endpoint(get_task_read))
    app.router.add_get("/console/api/tasks/{id}", _endpoint(get_task))
    app.router.add_get("/console/api/waits", _endpoint(get_waits))
    app.router.add_post("/console/api/waits", _endpoint(post_wait, mutation=True))
    app.router.add_post("/console/api/waits/clear", _endpoint(post_wait_clear, mutation=True))
    app.router.add_get("/console/api/schedules", _endpoint(get_schedules))
    app.router.add_get("/console/api/schedules/{id}/runs", _endpoint(get_schedule_runs))
    app.router.add_post("/console/api/schedules", _endpoint(post_schedules, mutation=True))
    app.router.add_post("/console/api/schedules/edit", _endpoint(post_schedules_edit, mutation=True))
    app.router.add_post("/console/api/schedules/action", _endpoint(post_schedules_action, mutation=True))
    app.router.add_post("/console/api/schedules/approve", _endpoint(post_schedules_approve, mutation=True))
    app.router.add_post("/console/api/schedules/global", _endpoint(post_schedules_global, mutation=True))
    app.router.add_get("/console/api/schedules/{id}/repair", _endpoint(get_schedule_repair))
    app.router.add_post("/console/api/schedules/repair", _endpoint(post_schedules_repair, mutation=True))
    app.router.add_get("/console/api/health", _endpoint(get_health))
    app.router.add_get("/console/api/inbox", _endpoint(get_inbox))
    app.router.add_get("/console/api/outbox", _endpoint(get_outbox))
    app.router.add_get("/console/api/messages/text", _endpoint(get_message_texts))
    app.router.add_get("/console/api/followups", _endpoint(get_followups))
    app.router.add_get("/console/api/suggestions", _endpoint(get_suggestions))
    app.router.add_post("/console/api/suggestions/preview", _endpoint(post_suggestions_preview, mutation=True))
    app.router.add_post("/console/api/suggestions/not-wanted/undo", _endpoint(post_not_wanted_undo, mutation=True))
    app.router.add_post("/console/api/prepare/preview", _endpoint(post_prepare_preview, mutation=True))
    app.router.add_get("/console/api/prepared", _endpoint(get_prepared))
    app.router.add_post("/console/api/code/change", _endpoint(post_code_change, mutation=True))
    app.router.add_post("/console/api/code/handoff/preview", _endpoint(post_code_handoff_preview, mutation=True))
    app.router.add_post("/console/api/code/handoff", _endpoint(post_code_handoff, mutation=True))
    app.router.add_get("/console/api/goals", _endpoint(get_goals))
    app.router.add_post("/console/api/goals", _endpoint(post_goals, mutation=True))
    app.router.add_post("/console/api/goals/update", _endpoint(post_goals_update, mutation=True))
    app.router.add_post("/console/api/goals/settings", _endpoint(post_goals_settings, mutation=True))
    app.router.add_post("/console/api/goals/heartbeat", _endpoint(post_goals_heartbeat, mutation=True))
    app.router.add_post("/console/api/goals/fire", _endpoint(post_goals_fire, mutation=True))
    app.router.add_get("/console/api/goals/talk", _endpoint(get_goals_talk))
    app.router.add_post("/console/api/goals/proposals/preview", _endpoint(post_goals_proposals_preview, mutation=True))
    app.router.add_get("/console/api/tools", _endpoint(get_tools))
    app.router.add_get("/console/api/tools/changes", _endpoint(get_tool_changes))
    app.router.add_post("/console/api/tools/class", _endpoint(post_tool_class, mutation=True))
    app.router.add_post("/console/api/tools/class/remove", _endpoint(post_tool_class_remove, mutation=True))
    app.router.add_post("/console/api/tools/permission", _endpoint(post_tool_permission, mutation=True))
    app.router.add_post("/console/api/tools/override", _endpoint(post_tool_override, mutation=True))
    app.router.add_get("/console/api/always-rules", _endpoint(get_always_rules))
    app.router.add_post("/console/api/always-rules/remove", _endpoint(post_always_rules_remove, mutation=True))
    app.router.add_get("/console/api/meeting-links", _endpoint(get_meeting_links))
    app.router.add_post("/console/api/meeting-links/preview", _endpoint(post_meeting_links_preview, mutation=True))
    app.router.add_post("/console/api/run/dry", _endpoint(post_run_dry, mutation=True))
    app.router.add_post("/console/api/owner/message", _endpoint(post_owner_message, mutation=True))
    app.router.add_get("/console/api/memory/graph", _endpoint(get_memory_graph))
    app.router.add_get("/console/api/memory/graph/search", _endpoint(get_memory_graph_search))
    app.router.add_get("/console/api/memory/graph/facts", _endpoint(get_memory_graph_facts))
    app.router.add_get("/console/api/memory/readers", _endpoint(get_memory_readers))
    app.router.add_get("/console/api/memory/viewas", _endpoint(get_memory_viewas))
    app.router.add_post("/console/api/memory/access/set", _endpoint(post_memory_access_set, mutation=True))
    app.router.add_post("/console/api/memory/access/forget", _endpoint(post_memory_access_forget, mutation=True))
    app.router.add_get("/console/api/memory/access/changes", _endpoint(get_memory_access_changes))
    app.router.add_post("/console/api/memory/access/undo", _endpoint(post_memory_access_undo, mutation=True))
    app.router.add_get("/console/api/memory/grants", _endpoint(get_memory_grants))
    app.router.add_get("/console/api/memory/reads", _endpoint(get_memory_reads))
    app.router.add_get("/console/api/memory/fact/history", _endpoint(get_memory_fact_history))
    app.router.add_get("/console/api/memory/entity", _endpoint(get_memory_entity))
    app.router.add_post("/console/api/memory/grants/preview", _endpoint(post_memory_grants_preview, mutation=True))
    app.router.add_post("/console/api/memory/grants/apply", _endpoint(post_memory_grants_apply, mutation=True))
    app.router.add_get("/console/api/memory/episodes", _endpoint(get_memory_episodes))
    app.router.add_get("/console/api/memory/episode", _endpoint(get_memory_episode))
    app.router.add_get("/console/api/memory/brain/facets", _endpoint(get_memory_brain_facets))
    app.router.add_get("/console/api/memory/files", _endpoint(get_memory_files))
    app.router.add_get("/console/api/memory/file", _endpoint(get_memory_file))
    app.router.add_post("/console/api/prepared/feed", _endpoint(post_prepared_feed, mutation=True))
    app.router.add_post("/console/api/prepared/post", _endpoint(post_prepared_post, mutation=True))
    app.router.add_get("/console/api/learned", _endpoint(get_learned))
    app.router.add_post("/console/api/learned", _endpoint(post_learned, mutation=True))
    app.router.add_post("/console/api/learned/edit", _endpoint(post_learned_edit, mutation=True))
    app.router.add_post("/console/api/learned/retire", _endpoint(post_learned_retire, mutation=True))
    app.router.add_get("/console/api/memory", _endpoint(get_memory))
    app.router.add_get("/console/api/dreams", _endpoint(get_dreams))
    app.router.add_get("/console/api/dreams/changes", _endpoint(get_dream_changes))
    app.router.add_post("/console/api/dreams/undo", _endpoint(post_dream_undo, mutation=True))
    app.router.add_post("/console/api/dreams/apply", _endpoint(post_dream_apply, mutation=True))
    app.router.add_post("/console/api/dreams/dismiss", _endpoint(post_dream_dismiss, mutation=True))
    app.router.add_post("/console/api/dreams/start", _endpoint(post_dream_start, mutation=True))
    app.router.add_post("/console/api/dreams/dry", _endpoint(post_dream_dry, mutation=True))
    app.router.add_get("/console/api/pages", _endpoint(get_pages))
    app.router.add_get("/console/api/settings", _endpoint(get_settings))
    app.router.add_post("/console/api/settings", _endpoint(post_settings, mutation=True))
    app.router.add_get("/console/api/groups", _endpoint(get_groups))
    app.router.add_post("/console/api/groups/mode", _endpoint(post_groups_mode, mutation=True))
    app.router.add_get("/console/events", get_events)
    # Connections (gate/connections.py): the console is tailnet-only and the owner's own, so
    # every call here counts as his.
    app.router.add_get("/console/api/connections", _endpoint(get_connections))
    app.router.add_post("/console/api/connections/add", _endpoint(post_connections_add, mutation=True))
    app.router.add_post("/console/api/connections/secret", _endpoint(post_connections_secret, mutation=True))
    app.router.add_post("/console/api/connections/test", _endpoint(post_connections_test, mutation=True))
    app.router.add_post("/console/api/connections/remove", _endpoint(post_connections_remove, mutation=True))
    app.router.add_get(r"/console/api/connections/logo/{domain:[A-Za-z0-9.-]{3,80}}", get_connection_logo)
    # Instances (instances.py): every assistant this server runs, and creating or removing one.
    app.router.add_get("/console/api/instances", _endpoint(get_instances))
    app.router.add_post("/console/api/instances/create", _endpoint(post_instances_create, mutation=True))
    app.router.add_post("/console/api/instances/remove", _endpoint(post_instances_remove, mutation=True))
    app.router.add_post("/console/api/instances/configure", _endpoint(post_instances_configure, mutation=True))
    app.router.add_post("/console/api/instances/secret", _endpoint(post_instances_secret, mutation=True))
    app.router.add_post("/console/api/instances/machine", _endpoint(post_instances_machine, mutation=True))
    app.router.add_post("/console/api/instances/value", _endpoint(post_instances_value, mutation=True))
    for path in ("/console/api/instances", "/console/api/instances/create", "/console/api/instances/remove",
                 "/console/api/instances/configure", "/console/api/instances/secret", "/console/api/instances/machine",
                 "/console/api/instances/value"):
        app.router.add_route("OPTIONS", path, _options)
    for path in ("/console/api/connections", "/console/api/connections/add", "/console/api/connections/secret",
                 "/console/api/connections/test", "/console/api/connections/remove"):
        app.router.add_route("OPTIONS", path, _options)
    for path in (
        "/console/api/overview", "/console/api/home", "/console/api/architecture", "/console/api/results", "/console/api/people", "/console/api/people/sync",
        "/console/api/people/directory", "/console/api/people/create", "/console/api/people/update",
        "/console/api/people/remove", "/console/api/people/contact/add", "/console/api/people/contact/remove",
        "/console/api/people/contact/move", "/console/api/people/contact/update", "/console/api/people/link",
        "/console/api/people/review", "/console/api/people/review/link", "/console/api/people/review/dismiss",
        "/console/api/roles", "/console/api/roles/delete", "/console/api/roles/rename", "/console/api/roles/members/add",
        "/console/api/roles/members/remove", "/console/api/roles/scopes/add", "/console/api/roles/scopes/remove", "/console/api/roles/set_level", "/console/api/roles/set_send", "/console/api/roles/set_notes",
        "/console/api/roles/set_memory", "/console/api/roles/chats/bind", "/console/api/roles/chats/unbind",
        "/console/api/knowledge",
        "/console/api/scopes", "/console/api/scopes/breakdown", "/console/api/requests",
        "/console/api/requests/decide", "/console/api/tasks", "/console/api/health",
        "/console/api/workstreams", "/console/api/workstreams/thread", "/console/api/workstreams/rename",
        "/console/api/workstreams/move", "/console/api/workstreams/archive", "/console/api/workstreams/create", "/console/api/approvals/ledger",
        "/console/api/proofs/open", "/console/api/proofs/picture", "/console/api/proofs/review",
        "/console/api/settings", "/console/api/groups", "/console/api/groups/mode",
        "/console/api/inbox", "/console/api/outbox", "/console/api/messages/text", "/console/api/media", "/console/api/tasks/rename", "/console/api/tasks/meta", "/console/api/tasks/create", "/console/api/tasks/state",
        "/console/api/tasks/update", "/console/api/tasks/read", "/console/api/followups", "/console/api/suggestions",
        "/console/api/suggestions/preview", "/console/api/suggestions/not-wanted/undo", "/console/api/prepare/preview", "/console/api/prepared/feed", "/console/api/prepared/post", "/console/api/learned", "/console/api/learned/edit", "/console/api/learned/retire", "/console/api/code/change", "/console/api/code/handoff", "/console/api/code/handoff/preview", "/console/api/memory", "/console/api/memory/graph", "/console/api/memory/graph/search", "/console/api/memory/graph/facts", "/console/api/memory/readers", "/console/api/memory/viewas", "/console/api/memory/access/set", "/console/api/memory/access/forget", "/console/api/memory/access/changes", "/console/api/memory/access/undo", "/console/api/memory/grants", "/console/api/memory/reads", "/console/api/memory/fact/history", "/console/api/memory/entity", "/console/api/memory/grants/preview", "/console/api/memory/grants/apply", "/console/api/pages",
        "/console/api/goals", "/console/api/goals/update", "/console/api/goals/settings", "/console/api/goals/heartbeat",
        "/console/api/goals/fire", "/console/api/goals/talk",
        "/console/api/goals/proposals/preview", "/console/api/meeting-links", "/console/api/meeting-links/preview",
        "/console/api/run/dry", "/console/api/owner/message",
        "/console/api/always-rules", "/console/api/always-rules/remove",
        "/console/api/tools", "/console/api/tools/changes", "/console/api/tools/class",
        "/console/api/tools/class/remove", "/console/api/tools/permission", "/console/api/tools/override",
        "/console/api/dreams", "/console/api/dreams/changes", "/console/api/dreams/undo", "/console/api/dreams/apply",
        "/console/api/dreams/dismiss", "/console/api/dreams/start", "/console/api/dreams/dry",
    ):
        app.router.add_route("OPTIONS", path, _options)
    app.router.add_route("OPTIONS", "/console/events", _options)
    # The runner terminal (terminal.py): a one-time ticket, then the WebSocket.
    from . import terminal
    terminal.register(app)
    app.router.add_route("OPTIONS", "/console/api/terminal/ticket", _options)


def _instance_bases(request: web.Request, rows: list) -> list:
    """Each instance's own console API, at the host the browser used to reach this one."""
    host = request.host.rsplit(":", 1)[0] if request.host.count(":") == 1 else request.host
    me = int(request.url.port or 0)
    for row in rows:
        port = int(row.get("port") or 0)
        row["api_base"] = f"http://{host}:{port}/console/api"
        row["events_url"] = f"http://{host}:{port}/console/events"
        row["current"] = bool(me and port == me)
    return rows


def _raw(data: Any, status: int = 200) -> web.Response:
    """Instances carry commands and folders as values the person copies; the display pass
    (which shortens paths for reading) would break them."""
    return web.json_response(data, status=status)


async def get_instances(request: web.Request) -> web.StreamResponse:
    import asyncio
    from .. import instances
    rows = await asyncio.to_thread(instances.listing)
    from .. import machines
    return _raw({"instances": _instance_bases(request, rows), "options": instances.options(),
                 "machine_key": await asyncio.to_thread(machines.public_key)})


async def post_instances_create(request: web.Request) -> web.StreamResponse:
    import asyncio
    from .. import instances
    body = await _payload(request)
    try:
        row = await asyncio.to_thread(instances.create, str(body.get("name") or ""), str(body.get("owner") or ""),
                                      memory=str(body.get("memory") or ""), agent=str(body.get("agent") or ""),
                                      model=str(body.get("model") or ""), machine=str(body.get("machine") or ""))
    except instances.InstanceError as exc:
        return _raw({"error": str(exc)}, status=400)
    rows = await asyncio.to_thread(instances.listing)
    return _raw({"created": _instance_bases(request, [row])[0], "instances": _instance_bases(request, rows)})


async def post_instances_configure(request: web.Request) -> web.StreamResponse:
    import asyncio
    from .. import instances
    body = await _payload(request)
    try:
        row = await asyncio.to_thread(instances.configure, str(body.get("slug") or ""),
                                      memory=str(body.get("memory") or ""), agent=str(body.get("agent") or ""),
                                      model=str(body.get("model") or ""), machine=str(body.get("machine") or ""),
                                      owner=str(body.get("owner") or ""))
    except instances.InstanceError as exc:
        return _raw({"error": str(exc)}, status=400)
    rows = await asyncio.to_thread(instances.listing)
    return _raw({"configured": _instance_bases(request, [row])[0], "instances": _instance_bases(request, rows)})


async def post_instances_secret(request: web.Request) -> web.StreamResponse:
    """One named secret into one bot's own env file. The value is never echoed or logged."""
    import asyncio
    from .. import instances
    body = await _payload(request)
    try:
        row = await asyncio.to_thread(instances.set_secret, str(body.get("slug") or ""), str(body.get("name") or ""),
                                      str(body.get("value") or ""))
    except instances.InstanceError as exc:
        return _raw({"error": str(exc)}, status=400)
    rows = await asyncio.to_thread(instances.listing)
    return _raw({"configured": _instance_bases(request, [row])[0], "instances": _instance_bases(request, rows)})


async def post_instances_value(request: web.Request) -> web.StreamResponse:
    """One of a bot's own contact names (Inkbox handle, Telegram @name) into its profile."""
    import asyncio
    from .. import instances
    body = await _payload(request)
    try:
        row = await asyncio.to_thread(instances.set_value, str(body.get("slug") or ""), str(body.get("name") or ""),
                                      str(body.get("value") or ""))
    except instances.InstanceError as exc:
        return _raw({"error": str(exc)}, status=400)
    rows = await asyncio.to_thread(instances.listing)
    return _raw({"configured": _instance_bases(request, [row])[0], "instances": _instance_bases(request, rows)})


async def post_instances_machine(request: web.Request) -> web.StreamResponse:
    """Point an ssh machine at a host (host, user, port); the local server and Vercel are fixed."""
    import asyncio
    from .. import instances, machines
    body = await _payload(request)
    try:
        await asyncio.to_thread(machines.set_machine, str(body.get("key") or ""), str(body.get("host") or ""),
                                str(body.get("user") or ""), int(body.get("port") or 0))
    except (machines.MachineError, ValueError) as exc:
        return _raw({"error": str(exc)}, status=400)
    rows = await asyncio.to_thread(instances.listing)
    return _raw({"instances": _instance_bases(request, rows), "options": instances.options()})


async def post_instances_remove(request: web.Request) -> web.StreamResponse:
    import asyncio
    from .. import instances
    body = await _payload(request)
    try:
        await asyncio.to_thread(instances.remove, str(body.get("slug") or ""))
    except instances.InstanceError as exc:
        return _raw({"error": str(exc)}, status=400)
    rows = await asyncio.to_thread(instances.listing)
    return _raw({"removed": str(body.get("slug") or ""), "instances": _instance_bases(request, rows)})


async def get_connections(request: web.Request) -> web.StreamResponse:
    from ..gate import connections
    return await _json_off(connections.listing)


def _conn_reply(res: Dict[str, Any]) -> web.StreamResponse:
    from ..gate import connections
    res = {k: v for k, v in res.items() if k != "token"}
    res["listing"] = connections.listing()
    status = {"refused": 403, "blocked": 403, "error": 400}.get(str(res.get("status")), 200)
    return _json(res, status=status)


async def post_connections_add(request: web.Request) -> web.StreamResponse:
    from ..gate import connections
    body = await _payload(request)
    secret = str(body.pop("secret", "") or "")
    return _conn_reply(await connections.add(body, by_owner=True, secret=secret))


async def post_connections_secret(request: web.Request) -> web.StreamResponse:
    from ..gate import connections
    body = await _payload(request)
    return _conn_reply(await connections.set_secret(str(body.get("name") or ""), str(body.get("secret") or ""),
                                                    by_owner=True))


async def post_connections_test(request: web.Request) -> web.StreamResponse:
    from ..gate import connections
    body = await _payload(request)
    return _conn_reply(await connections.test(str(body.get("name") or ""), by_owner=True))


async def post_connections_remove(request: web.Request) -> web.StreamResponse:
    from ..gate import connections
    body = await _payload(request)
    return _conn_reply(await connections.remove(str(body.get("name") or ""), by_owner=True))


async def get_connection_logo(request: web.Request) -> web.StreamResponse:
    from ..gate import connections
    data = await connections.logo_bytes(request.match_info.get("domain", ""))
    if not data:
        raise web.HTTPNotFound()
    return web.Response(body=data, content_type="image/png", headers={"Cache-Control": "public, max-age=604800"})


async def _options(request: web.Request) -> web.StreamResponse:
    # Actual CORS headers are added by the cors_gate middleware; this handler just
    # needs to exist so aiohttp's router has a 2xx response for OPTIONS to decorate.
    return web.Response(status=204)

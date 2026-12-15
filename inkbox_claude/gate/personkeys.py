"""Every person carries their email addresses and Telegram ids as contacts (2026-12-15).

A person's correspondence and access are found by the keys on their record, so the keys have to be
there: an email address, a Telegram id, a Telegram @username. They are filled in from what the
sources already know, and only on exact identity:

  - Telegram (the owner's own account, read-only through the telegram-user client, and the bot's
    own inbound): a Telegram user's id and @username are one person; when the owner's account shows
    the user's phone and that phone is on a person, the id and @username go on that person.
  - Apple Contacts (gate/contactnames.py): one card that lists an email and a phone (or a Telegram
    user's phone) makes them one person, so the email goes on the person with the phone.
  - Mail (mailledger.py): the addresses the owner corresponds with. An address is itself the key; on
    its own it only ever reaches someone through a Contacts card or the review list.

What this never does:

  - link on a name. Two different people can share a first name. A source key whose name matches a
    person, and two records whose names match, go to the review list on the console's People page,
    where the owner's Link decides (link_people, recorded so it can be undone).
  - move a key. A key already on another person is never taken from them. When an exact key proves
    two records are one person they are linked (store.link_by_contact: recorded, undoable, and only
    when it raises nobody's access); when that is not allowed the pair goes to the review list.
  - add a phone number. Phones are only compared; the keys put on a person are emails and Telegram
    ids and usernames.
  - touch the owner's own record.

It runs inside the contacts sync (contactnames.run_once) and once at startup as a backfill. Running it
again changes nothing: a key already on the person is skipped and a review item is kept once.
`plan` reads only, so the same code gives the dry run (python -m inkbox_claude.gate.personkeys).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .peopleindex import same_name

logger = logging.getLogger(__name__)

ATTACH_KINDS = ("email", "telegram", "telegram_username")
MATCH_KINDS = ("email", "phone", "telegram", "telegram_username")


@dataclass
class Claim:
    """Keys one source shows belong to one human, with the name it gave them."""
    source: str
    keys: List[Tuple[str, str]]
    name: str = ""


@dataclass
class Plan:
    attach: List[Dict[str, Any]] = field(default_factory=list)   # {person_id, kind, raw, source}
    link: List[Dict[str, Any]] = field(default_factory=list)     # {person_ids, keys, free, names, source}
    review: List[Dict[str, Any]] = field(default_factory=list)   # {kind, person_ids, keys, names, source, detail}


def key_of(kind: str, raw: Any) -> Optional[Tuple[str, str]]:
    """(kind, raw) cleaned to the form the store keeps, or None when it is not a usable key."""
    v = str(raw or "").strip()
    if kind == "telegram":
        v = v.split(":", 1)[1] if v.lower().startswith("telegram:") else v
        return ("telegram", v) if v.isdigit() else None
    if kind == "telegram_username":
        v = v.lstrip("@").lower()
        return ("telegram_username", "@" + v) if re.fullmatch(r"[a-z0-9_]{4,64}", v) else None
    if kind == "email":
        v = v.lower()
        return ("email", v) if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v) else None
    if kind == "phone":
        digits = re.sub(r"\D", "", v)
        return ("phone", digits) if 10 <= len(digits) <= 15 and not re.search(r"[A-Za-z]", v) else None
    return None


def _tokens(name: str) -> str:
    return " ".join(re.findall(r"[^\W\d_]+", str(name or "").casefold()))


def names_match(a: str, b: str) -> bool:
    """A name-only candidate: one name is the other with words added ("Sam" and "Sam Lee"), compared
    on letters only. Never enough to link; only enough to ask."""
    ta, tb = _tokens(a), _tokens(b)
    return bool(ta and tb) and same_name(ta, tb)


def _person_names(person: Dict[str, Any]) -> List[str]:
    names = [person.get("display") or "", person.get("contact_name") or "", *(person.get("alt_names") or [])]
    return [n for n in dict.fromkeys(names) if _tokens(n)]


# --- claims from each source -------------------------------------------------------------------

def claims_from_telegram(identities: Iterable[Dict[str, Any]]) -> List[Claim]:
    """One claim per Telegram user: their id, @username and (when shown) phone."""
    out = []
    for u in identities or []:
        keys = [k for k in (key_of("telegram", u.get("id")), key_of("telegram_username", u.get("username")),
                            key_of("phone", u.get("phone"))) if k]
        if keys:
            src = "telegram" if "account" in str(u.get("source") or "account") else "inbound"
            out.append(Claim(src, keys, str(u.get("name") or "")))
    return out


def claims_from_mail(rows: Iterable[Dict[str, Any]]) -> List[Claim]:
    out = []
    for r in rows or []:
        k = key_of("email", r.get("address"))
        if k:
            out.append(Claim("mail", [k], str(r.get("name") or "")))
    return out


def claims_from_contacts(matches: Iterable[Dict[str, Any]], extra_keys: Optional[Dict[str, List[str]]] = None
                         ) -> List[Claim]:
    """One claim per Apple contact card the Mac answered for: every asked handle the card owns, plus
    any key the gateway asked through one of them (a Telegram id asked as that user's phone)."""
    out = []
    for m in matches or []:
        keys: List[Tuple[str, str]] = []
        for h in m.get("handles") or []:
            k = key_of("email" if "@" in str(h) else "phone", h)
            if k:
                keys.append(k)
            for extra in (extra_keys or {}).get(str(h), []):
                kind, _, value = extra.partition(":")
                ek = key_of(kind, value)
                if ek:
                    keys.append(ek)
        if keys:
            out.append(Claim("apple_contacts", list(dict.fromkeys(keys)), str(m.get("name") or "")))
    return out


# --- planning (reads only) ---------------------------------------------------------------------

def _owners(store: Any, keys: List[Tuple[str, str]]) -> Tuple[set, Dict[Tuple[str, str], Optional[str]]]:
    owners, holder = set(), {}
    for k in keys:
        held, pid = store.owner_of_key(*k)
        holder[k] = pid if held else None
        if pid:
            owners.add(pid)
    return owners, holder


def plan(store: Any, claims: Iterable[Claim], *, people: Optional[List[Dict[str, Any]]] = None) -> Plan:
    """What the claims would change, without changing anything."""
    out = Plan()
    cmdr = store.commander_person_id()
    people = people if people is not None else store.list_people()
    seen_attach = set()
    for c in claims:
        keys = [k for k in dict.fromkeys(c.keys) if k[0] in MATCH_KINDS]
        if not keys:
            continue
        owners, holder = _owners(store, keys)
        if cmdr and cmdr in owners:
            continue
        free = [k for k in keys if k[0] in ATTACH_KINDS and not holder[k]]
        if not owners:
            if free and _tokens(c.name):
                for p in people:
                    if p["id"] != cmdr and any(names_match(c.name, n) for n in _person_names(p)):
                        out.review.append({"kind": "name", "person_ids": [p["id"]],
                                           "keys": [f"{k}:{v}" for k, v in free],
                                           "names": [c.name, p.get("display") or ""], "source": c.source,
                                           "detail": "same name"})
            continue
        if len(owners) == 1:
            pid = next(iter(owners))
            for k in free:
                if (pid, k) not in seen_attach:
                    seen_attach.add((pid, k))
                    out.attach.append({"person_id": pid, "kind": k[0], "raw": k[1], "source": c.source})
            continue
        out.link.append({"person_ids": sorted(owners), "keys": [f"{k}:{v}" for k, v in keys],
                         "free": free, "names": [c.name], "source": c.source})
    return out


def name_pairs(store: Any, *, people: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Two records whose names match and that share no exact key: a candidate to review, never a link."""
    cmdr = store.commander_person_id()
    people = [p for p in (people if people is not None else store.list_people()) if p["id"] != cmdr]
    out = []
    for i, a in enumerate(people):
        for b in people[i + 1:]:
            pair = next(((x, y) for x in _person_names(a) for y in _person_names(b) if names_match(x, y)), None)
            if pair:
                out.append({"kind": "name", "person_ids": sorted([a["id"], b["id"]]), "keys": [],
                            "names": [a.get("display") or "", b.get("display") or ""], "source": "people",
                            "detail": "same name"})
    return out


# --- applying ----------------------------------------------------------------------------------

def apply(store: Any, p: Plan) -> Dict[str, Any]:
    """Make the plan true. Returns counts and, per source, the people who gained an email or a
    Telegram key."""
    counts: Dict[str, Any] = {"attached": 0, "linked": 0, "review": 0, "conflicts": 0, "gained": {}}

    def gained(source: str, pid: str, kind: str) -> None:
        bucket = counts["gained"].setdefault(source, {"email": set(), "telegram": set()})
        bucket["email" if kind == "email" else "telegram"].add(pid)

    def review(item: Dict[str, Any]) -> None:
        res = store.review_note(item["kind"], item["person_ids"], item["keys"], names=item.get("names"),
                                source=item.get("source") or "", detail=item.get("detail") or "")
        if res.get("new"):
            counts["review"] += 1

    for a in p.attach:
        res = store.attach_identity_key(a["person_id"], a["kind"], a["raw"], source=f"identity:{a['source']}")
        if res.get("ok"):
            counts["attached"] += 1
            gained(a["source"], a["person_id"], a["kind"])
        elif res.get("conflict"):
            counts["conflicts"] += 1
            review({"kind": "conflict", "person_ids": [a["person_id"], res.get("existing_person_id") or ""],
                    "keys": [f"{a['kind']}:{a['raw']}"], "source": a["source"], "detail": "key on another person"})
    for item in p.link:
        res = store.link_by_contact(item["person_ids"], item["keys"], reason=f"identity:{item['source']}")
        if res.get("action") == "linked":
            counts["linked"] += len(res.get("linked") or [])
            for kind, raw in item["free"]:
                r = store.attach_identity_key(res["kept"], kind, raw, source=f"identity:{item['source']}")
                if r.get("ok"):
                    counts["attached"] += 1
                    gained(item["source"], res["kept"], kind)
        elif res.get("action") == "skipped":
            counts["conflicts"] += 1
            review({"kind": "conflict", "person_ids": item["person_ids"], "keys": item["keys"],
                    "names": item.get("names"), "source": item["source"],
                    "detail": str(res.get("why") or "not linked")})
    for item in p.review:
        review(item)
    counts["gained"] = {s: {k: len(v) for k, v in b.items()} for s, b in counts["gained"].items()}
    return counts


def sync(store: Any, claims: Iterable[Claim], *, pairs: bool = True) -> Dict[str, Any]:
    """Plan and apply in one step; with `pairs`, also put same-named records on the review list."""
    claims = list(claims)
    p = plan(store, claims)
    if pairs:
        p.review.extend(name_pairs(store))
    res = apply(store, p)
    if res["attached"] or res["linked"] or res["review"]:
        logger.info("[personkeys] %s key(s) added, %s record(s) linked, %s new to review",
                    res["attached"], res["linked"], res["review"])
    return res


# --- the sources, read -------------------------------------------------------------------------

def mail_rows() -> List[Dict[str, Any]]:
    try:
        from .. import mailledger
        return mailledger.correspondents()
    except Exception:
        logger.debug("[personkeys] mail correspondents unavailable", exc_info=True)
        return []


def extra_contact_handles(store: Any, mail: Iterable[Dict[str, Any]],
                          identities: Optional[List[Dict[str, Any]]] = None) -> Dict[str, List[str]]:
    """Handles to ask Apple Contacts about beyond the people Blatbot already has, mapped to the keys
    they stand for: a Telegram user's phone (for their id), an address the owner corresponds with,
    and an unlinked email. Asked so that a card listing one of these and a known person's phone puts
    the email or the Telegram id on that person."""
    from .macmessages import e164
    out: Dict[str, List[str]] = {}
    for u in (identities if identities is not None else store.telegram_identities()):
        q = e164("+" + re.sub(r"\D", "", u.get("phone") or "")) if u.get("phone") else ""
        if q:
            out.setdefault(q, []).append(f"telegram:{u['id']}")
            if u.get("username"):
                out.setdefault(q, []).append(f"telegram_username:@{u['username']}")
    for r in mail or []:
        k = key_of("email", r.get("address"))
        if k:
            out.setdefault(k[1], [])
    for c in store.unlinked_contacts():
        if c.get("kind") == "email" and key_of("email", c.get("value")):
            out.setdefault(str(c["value"]).lower(), [])
    return out


def source_claims(store: Any, mail: Optional[List[Dict[str, Any]]] = None) -> List[Claim]:
    """The claims that need no Mac: Telegram users (account and inbound) and mail correspondents."""
    return claims_from_telegram(store.telegram_identities()) + claims_from_mail(mail if mail is not None else mail_rows())


def dry_run(store: Any, claims_by_source: Dict[str, List[Claim]]) -> Dict[str, Any]:
    """Per source: the people who would gain an email or a Telegram key, the links, and what would go
    to the review list. Reads only."""
    people = store.list_people()
    names = {p["id"]: p.get("display") or "" for p in people}
    report: Dict[str, Any] = {}
    for source, claims in claims_by_source.items():
        p = plan(store, claims, people=people)
        email = {a["person_id"] for a in p.attach if a["kind"] == "email"}
        tg = {a["person_id"] for a in p.attach if a["kind"] != "email"}
        report[source] = {
            "claims": len(claims),
            "gain_email": sorted(names.get(x, x) for x in email),
            "gain_telegram": sorted(names.get(x, x) for x in tg),
            "links": [[names.get(x, x) for x in item["person_ids"]] for item in p.link],
            "name_only": sorted({f"{r['names'][0]} ~ {names.get(r['person_ids'][0], '')}" for r in p.review}),
        }
    report["people_pairs"] = sorted(" ~ ".join(r["names"]) for r in name_pairs(store, people=people))
    return report


async def live_dry_run(*, mail_live: bool = False, mail_budget: int = 2000) -> Dict[str, Any]:
    """The dry run on the live store: every source read (read-only) and planned, nothing written.
    The Telegram users and any mail headers read are held in memory only."""
    from . import contactnames, tgread
    from .macmessages import e164
    from .store import Store
    store = Store(os.getenv("GATE_DB_PATH"))
    identities = [dict(u, source="account") for u in await tgread.account_users()]
    mail = mail_rows()
    if mail_live:
        from .. import mailledger
        state: Dict[str, Any] = {}
        await mailledger.backfill_correspondents(state, mailledger.Reader(), budget=mail_budget)
        seen = {r["address"] for r in mail}
        mail = mail + [r for r in mailledger.correspondents(state) if r["address"] not in seen]
    queries, telegram = contactnames.gather(store)
    phones = {u["id"]: u["phone"] for u in identities if u.get("phone")}
    extra_keys: Dict[str, List[str]] = {}
    for tg_id in telegram:
        q = e164("+" + re.sub(r"\D", "", phones.get(tg_id, ""))) if phones.get(tg_id) else ""
        if q:
            extra_keys.setdefault(q, []).append(f"telegram:{tg_id}")
    for q, ks in extra_contact_handles(store, mail, identities).items():
        extra_keys.setdefault(q, []).extend(k for k in ks if k not in extra_keys.get(q, []))
    handles = sorted(set(queries) | set(extra_keys))
    answer = await asyncio.to_thread(contactnames._ask_in_chunks, contactnames._ask_mac, handles) if handles else []
    report = dry_run(store, {
        "telegram": claims_from_telegram(identities),
        "inbound": [],
        "mail": claims_from_mail(mail),
        "apple_contacts": claims_from_contacts(answer or [], extra_keys),
    })
    report["read"] = {"telegram_users": len(identities), "telegram_with_phone": len(phones),
                      "mail_correspondents": len(mail), "contacts_asked": len(handles),
                      "contacts_answered": None if answer is None else len(answer)}
    return report


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Dry run: who would gain an email or a Telegram id, per source.")
    ap.add_argument("--dry-run", action="store_true", required=True)
    ap.add_argument("--mail-live", action="store_true", help="also read mail headers now (in memory only)")
    args = ap.parse_args()
    print(json.dumps(asyncio.run(live_dry_run(mail_live=args.mail_live)), indent=1))

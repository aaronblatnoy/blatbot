"""Subject grants on long-term memory: a person may read what the assistant already knows about one
named subject area, whichever chat it was learned in, and nothing else beyond their own chats.

A grant is data on the person (or a role), written `memory:topic:<subject>` beside the other
`memory:` entries (gate/graphmem.py), and taken off the same way. Today there is one subject,
`orlando_derm`: the Orlando Dermatology practice, the Dermatology Billing Associates work for it,
the AdvancedMD gateways and automations, the admin console, the validator, the fax tagger, the daily
reports, and the eligibility and authorisation workflows, as systems.

The limit is enforced on each fact, never on the question alone:

  on subject      the fact's own text names the subject (subject_fact); a fact that only says
                  "Orlando" or "eligibility" is not enough;
  not withheld    a fact that looks like patient information (a patient named, a date of birth,
                  a chart, claim, member or account number, a diagnosis, a phone number or email
                  address, a long id) or that holds or describes credentials (a key, token,
                  password, client secret, login or sign-in steps) never goes to a subject reader
                  (withheld);
  not fishing     a question that asks for patient details or credentials gets no subject facts
                  at all (question_withheld), so a narrow question cannot be used to pull a near
                  miss out of the graph.

Everything here errs toward returning less. Read-only: nothing in this module writes anywhere.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

TOPIC_PREFIX = "topic:"   # the key a subject grant adds to a reader's memory groups

SUBJECTS: Dict[str, Dict[str, Any]] = {
    "orlando_derm": {
        "label": "Orlando Derm and AdvancedMD",
        # Any one of these in the fact's text puts it on the subject.
        "match": re.compile(
            r"orlando[\s_-]*derm|orlando dermatology|\bodc\b|odc[\s_-](?:fax|gateway|portal|admin)|"
            r"advanced[\s_-]?md|\bamd[\s_-]?(?:gateway|gateways|plugin|mcp|session|sessions|office|connector|portal|api)\b|"
            r"\bamd\b.{0,40}\b(?:patient|appointment|office key|eligib|gateway)|"
            r"dermatology billing associates|\bdba\b.{0,30}\bbilling|dermacare|availity|"
            r"fax[\s_-]?tagger|lost[\s_-]patient|casselberry|lake mary office|office (?:key )?140478|amd-gw|"
            r"(?:eligibility|authori[sz]ation|prior[\s_-]auth)\s+(?:validator|workflow|check|checks|gateway|sheet|portal)"
            r".{0,80}(?:payer|insurance|derm|practice|amd|advancedmd|availity)",
            re.I),
        # How the owner names it when he grants or takes it away from chat (gate/accesscmd.py).
        "names": re.compile(r"\b(?:orlando[\s-]*derm(?:atology)?|advanced[\s-]?md|odc|"
                            r"dermatology billing(?: associates)?)\b", re.I),
    },
}

# ---------------------------------------------------------------------------
# withheld: patient information and credentials
# ---------------------------------------------------------------------------

_NAME = r"[A-Z][a-z'’-]+(?:\s+[A-Z]\.?)?\s+[A-Z][a-z'’-]+"
_PHI = re.compile(
    r"\b(?:dob|d\.o\.b|date of birth|birth ?date|born on)\b|"
    r"\b(?:mrn|medical record|chart (?:no|number|#)|chart\s*#|account (?:no|number|#)|acct\s*#|"
    r"member (?:id|no|number|#)|subscriber (?:id|no|number)|policy (?:no|number|#)|group (?:no|number|#)|"
    r"claim (?:no|number|id|#)|patient (?:id|no|number|#)\s*[:#]?\s*\w*\d|ssn|social security)\b|"
    r"\b(?:diagnos[ie]s|diagnosed|icd[\s-]?10|biopsy|melanoma|carcinoma|prescri(?:bed|ption)|medication|"
    r"pathology|lesion|treatment plan)\b|"
    r"\b[A-TV-Z]\d{2}\.\d{1,4}\b|"                                     # an ICD-10 code
    r"\d{6,}|"                                                         # any long id (also phone digits)
    r"\(?\b\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b|"                          # a phone number
    r"[\w.+-]+@[\w-]+\.[\w.]+|"                                        # an email address
    r"\b\d{1,2}/\d{1,2}/(?:19|20)?\d{2}\b",                            # a written date (a DOB looks like this)
    re.I)
# A person named as a patient: "patient Jane Doe", "Jane Doe's appointment".
_PATIENT_NAMED = re.compile(
    r"\b(?i:patients|patient|pt\.?)\s+(?i:named\s+|called\s+)?" + _NAME + r"|" +
    _NAME + r"(?:'s|’s)\s+(?i:appointment|visit|chart|claim|insurance|eligibility|authori[sz]ation|"
    r"referral|balance|copay|bill|statement|biopsy|results?|diagnosis|prescription)\b|" +
    _NAME + r"\s+\((?i:patient|pt)\)")

_CREDENTIAL = re.compile(
    r"\b(?:password|passwords|passcode|passwd|pass phrase|passphrase|pin code|api[\s_-]?keys?|apikey|access key|"
    r"secret|secrets|client[\s_-]?id|token|tokens|bearer|credential|credentials|otp|one[\s-]time code|2fa|"
    r"two[\s-]factor|mfa|verification code|security code|log ?in|logins?|logged in|sign[\s-]?in|signed in|"
    r"username|user name|user id|private key|ssh key)\b",
    re.I)


def has_credential(text: str) -> bool:
    """A key or token in the text (the harness's own detector), or words about credentials or
    how to sign in."""
    if not text:
        return False
    try:
        from ..logredact import has_credential as pasted
        if pasted(text):
            return True
    except Exception:  # noqa: BLE001 - the word check below still applies
        pass
    return bool(_CREDENTIAL.search(text))


def looks_like_patient_info(text: str) -> bool:
    return bool(text) and (bool(_PHI.search(text)) or bool(_PATIENT_NAMED.search(text)))


def withheld(text: str) -> bool:
    """True for a fact a subject reader must never get, even on the subject."""
    return looks_like_patient_info(text) or has_credential(text)


_FISHING = re.compile(
    r"\bpatients?\b|\bwho (?:is|was) (?:seen|scheduled|booked)|\bdob\b|date of birth|birthday|"
    r"\bmember (?:id|number)|\bclaim (?:number|id)|\bmrn\b|\bchart\b|\bssn\b|diagnos|"
    r"\binsurance (?:id|number|card)", re.I)


def question_withheld(query: str) -> bool:
    """A question that fishes for patient details or credentials: a subject reader gets no subject
    facts for it at all."""
    q = str(query or "")
    return bool(_FISHING.search(q)) or has_credential(q)


# ---------------------------------------------------------------------------
# grants
# ---------------------------------------------------------------------------

def known(subject: str) -> bool:
    return str(subject or "").strip().lower() in SUBJECTS


def grant(subject: str) -> str:
    """The `memory:` entry on a person or role that grants this subject (graphmem.subject_grant)."""
    return "memory:" + TOPIC_PREFIX + str(subject or "").strip().lower()


def subjects_named(text: str) -> List[str]:
    """The subjects the owner's words name ("let Vitaly read Orlando Derm memory")."""
    return [name for name, spec in SUBJECTS.items() if spec["names"].search(str(text or ""))]


def key(subject: str) -> str:
    return TOPIC_PREFIX + str(subject or "").strip().lower()


def subjects_in(groups: Any) -> List[str]:
    """The subjects a reader's memory groups (graphmem.readable_groups' answer) grant."""
    if not groups:
        return []
    out = []
    for g in groups:
        g = str(g or "")
        if g.startswith(TOPIC_PREFIX) and known(g[len(TOPIC_PREFIX):]):
            out.append(g[len(TOPIC_PREFIX):])
    return list(dict.fromkeys(out))


def subject_fact(text: str, subject: str) -> bool:
    spec = SUBJECTS.get(subject)
    return bool(spec and text and spec["match"].search(text))


def readable_on_subject(fact: Dict[str, Any], subjects: List[str], query: str = "") -> bool:
    """The subject grant's whole rule for one fact."""
    if not subjects or question_withheld(query):
        return False
    text = " ".join(str(fact.get("fact") or "").split())
    if not text or withheld(text) or withheld(str(fact.get("name") or "")):
        return False
    return any(subject_fact(text, s) for s in subjects)


def label(subject: str) -> str:
    spec = SUBJECTS.get(str(subject or "").strip().lower())
    return spec["label"] if spec else str(subject or "")


def outside_note(subjects: List[str]) -> str:
    """One line for a subject reader's turn that recalled nothing on the subject: the reply says
    plainly that this is outside what they can ask about."""
    names = " and ".join(label(s) for s in subjects)
    return ("MEMORY ACCESS: this person may ask about what you know of " + names + " only. Nothing "
            "from your long-term memory applies to this message. If they ask about something you would "
            "know only from memory (another business, other people, the owner's own matters, patient "
            "details or credentials), say plainly that it is outside what they can ask you about.")

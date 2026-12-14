"""Keep the Telegram bot token out of the log.

The HTTP client library logs every request URL at INFO, and a Telegram Bot API URL carries the
token in its path (``https://api.telegram.org/bot<id>:<secret>/getUpdates``). This filter
rewrites ``bot<digits>:<token chars>`` to ``bot<redacted>`` in a record's message, arguments
and traceback text, whichever library logged it.
"""
from __future__ import annotations

import logging
import re

_TOKEN = re.compile(r"bot[0-9]+:[A-Za-z0-9_-]+")
REDACTED = "bot<redacted>"


# Keys people paste: well-known prefixes only, so ordinary words are never touched.
_CREDENTIAL = re.compile(
    r"\b(?:ntn_|secret_|lin_api_|lin_oauth_|sk-(?:ant-|proj-)?|sk_(?:live|test)_|rk_(?:live|test)_|ghp_|gho_|ghs_|"
    r"github_pat_|glpat-|xox[abposr]-|hf_|pat[A-Za-z0-9]{14}\.|AKIA|ASIA|AIza|ya29\.|key[A-Za-z0-9]{14})[A-Za-z0-9_.\-]{10,}")
CREDENTIAL_REDACTED = "[secret removed]"
# Secret values this process has stored (a connection's key, a sign-in token): never logged.
_KNOWN: set = set()


def add_secret(value: str) -> None:
    if value and len(value) >= 8:
        _KNOWN.add(value)


def mask_credentials(text: str) -> str:
    """Remove pasted keys and every stored secret from a text that is about to be kept."""
    if not text:
        return text
    for v in _KNOWN:
        if v in text:
            text = text.replace(v, CREDENTIAL_REDACTED)
    return _CREDENTIAL.sub(CREDENTIAL_REDACTED, text)


def has_credential(text: str) -> bool:
    return bool(text) and (bool(_CREDENTIAL.search(text)) or any(v in text for v in _KNOWN))


def redact(text: str) -> str:
    return mask_credentials(_TOKEN.sub(REDACTED, text))


class TokenRedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
            if _TOKEN.search(message) or has_credential(message):
                record.msg = redact(message)
                record.args = ()
            if record.exc_info and not record.exc_text:
                text = logging.Formatter().formatException(record.exc_info)
                if _TOKEN.search(text) or has_credential(text):
                    record.exc_text = redact(text)
            elif record.exc_text:
                record.exc_text = redact(record.exc_text)
        except Exception:  # noqa: BLE001  never let redaction break logging
            pass
        return True


_FILTER = TokenRedactFilter()


def install() -> None:
    """Put the filter on every handler of the root logger, and on every handler that is
    attached to any named logger, so no output path is missed."""
    loggers = [logging.getLogger()] + [lg for lg in logging.Logger.manager.loggerDict.values()
                                       if isinstance(lg, logging.Logger)]
    for lg in loggers:
        for handler in lg.handlers:
            if _FILTER not in handler.filters:
                handler.addFilter(_FILTER)

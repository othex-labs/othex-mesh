"""Keep channel keys, other secrets and search words out of the HTTP access log.

Request paths can carry a channel key (32 hex chars), a secret or what somebody
searched for in the query string. uvicorn logs every request line, and the log
also feeds the debug dump, so the access logger gets a filter that swaps those
values for "<redacted>".
"""

from __future__ import annotations

import logging
import re
from urllib.parse import unquote_plus

REDACTED = "<redacted>"
ACCESS_LOGGER = "uvicorn.access"

# A run of 32 or more hex characters: channel keys, public keys, tokens.
_HEX_RUN = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32,}(?![0-9A-Fa-f])")
_PARAM = re.compile(r"[?&][^&\s]+?(?=[&\s]|\"?(?:\s|$))")
_PIECE = re.compile(r"([?;])")  # some clients separate with these, others mean them
# Query values whose name is (or ends in) secret or key (?key=..., &channel_secret=...), and
# the ones a person types: search words and names.
_PRIVATE_NAME = re.compile(r"(?:.*[_.-])?(?:secret|key|q|query|search|text|name)", re.IGNORECASE)


def _param(match: re.Match[str]) -> str:
    start, rest = match.group()[0], match.group()[1:]
    at = 0
    for piece in _PIECE.split(rest):
        name, equals, _ = piece.partition("=")
        if equals and _PRIVATE_NAME.fullmatch(unquote_plus(name)):
            return f"{start}{rest[:at]}{name}={REDACTED}"  # and all that follows in it
        at += len(piece)
    return match.group()


def redact(text: str) -> str:
    return _HEX_RUN.sub(REDACTED, _PARAM.sub(_param, text))


class AccessLogRedactor(logging.Filter):
    """Redacts every string argument (the path), or the whole line when it has no args.

    uvicorn's access formatter unpacks the args tuple by position, so the shape
    is kept: only string items are rewritten.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.args, tuple) and record.args:
                record.args = tuple(redact(a) if isinstance(a, str) else a for a in record.args)
            elif isinstance(record.args, dict) and record.args:
                record.args = {
                    k: redact(v) if isinstance(v, str) else v for k, v in record.args.items()
                }
            elif isinstance(record.msg, str):
                # A pre-formatted line (no args); templates with args stay as they are.
                record.msg = redact(record.msg)
        except Exception:
            pass  # never drop a log line over redaction
        return True


def install(logger_name: str = ACCESS_LOGGER) -> AccessLogRedactor:
    """Add the filter once (safe to call again after logging is reconfigured)."""
    target = logging.getLogger(logger_name)
    for existing in target.filters:
        if isinstance(existing, AccessLogRedactor):
            return existing
    redactor = AccessLogRedactor()
    target.addFilter(redactor)
    return redactor

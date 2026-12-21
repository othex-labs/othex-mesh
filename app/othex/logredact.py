"""Keep channel keys and other secrets out of the HTTP access log.

Request paths can carry a channel key (32 hex chars) or a secret in the query
string. uvicorn logs every request line, and the log also feeds the debug dump,
so the access logger gets a filter that swaps those values for "<redacted>".
"""

from __future__ import annotations

import logging
import re

REDACTED = "<redacted>"
ACCESS_LOGGER = "uvicorn.access"

# A run of 32 or more hex characters: channel keys, public keys, tokens.
_HEX_RUN = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32,}(?![0-9A-Fa-f])")
# Query values whose name is (or ends in) secret or key: ?key=..., &channel_secret=...
_SECRET_PARAM = re.compile(r"([?&;](?:[^=&;\s]*[_.-])?(?:secret|key)=)[^&;\s\"]*", re.IGNORECASE)


def redact(text: str) -> str:
    text = _SECRET_PARAM.sub(lambda m: m.group(1) + REDACTED, text)
    return _HEX_RUN.sub(REDACTED, text)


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

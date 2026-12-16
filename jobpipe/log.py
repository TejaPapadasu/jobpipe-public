"""Logging with a run ID on every line and a filter that redacts secrets and contact details."""

from __future__ import annotations

import logging
import os
import re
import sys
import uuid

RUN_ID = uuid.uuid4().hex[:8]

SECRET_ENV_NAMES = (
    "CLAUDE_CODE_OAUTH_TOKEN",
    "ANTHROPIC_API_KEY",
    "GOOGLE_CLIENT_SECRET",
    "GOOGLE_REFRESH_TOKEN",
    "GOOGLE_CLIENT_ID",
    "JSEARCH_API_KEY",
    "NTFY_TOPIC",
)

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Phone-like: 10+ digits with optional separators, e.g. +1(425)-555-0100 or 425 555 0100.
_PHONE = re.compile(r"(?<![\w:/#=])\+?\d{0,3}[\s.-]?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\w)")
_BEARER = re.compile(r"(?i)(bearer\s+|token[=:]\s*|key[=:]\s*)[A-Za-z0-9._\-]{12,}")


def redact(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Hide secret values, email addresses and phone numbers in a log message."""
    secrets = [os.environ.get(n, "") for n in SECRET_ENV_NAMES] + list(extra_secrets)
    for value in secrets:
        if value and len(value) >= 6:
            text = text.replace(value, "[secret]")
    text = _BEARER.sub(lambda m: m.group(1) + "[secret]", text)
    text = _EMAIL.sub("[email]", text)
    text = _PHONE.sub("[phone]", text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # malformed args: keep the raw template
            message = str(record.msg)
        record.msg = redact(message)
        record.args = ()
        record.run_id = RUN_ID
        return True


def setup_logging(verbose: bool = False) -> None:
    root = logging.getLogger()
    if any(isinstance(f, RedactingFilter) for h in root.handlers for f in h.filters):
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.addFilter(RedactingFilter())
    handler.setFormatter(logging.Formatter("%(asctime)s %(run_id)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S"))
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)

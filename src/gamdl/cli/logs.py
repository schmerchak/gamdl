"""A private, rotating diagnostic log with credentials removed."""

from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_LEVELS = ("off", "error", "warning", "info", "debug")
_ROOT = "gamdl"
_HOME = str(Path.home())

_REDACTIONS = (
    # Signed media and license URLs carry their credentials in the query.
    (re.compile(r"(https?://[^\s'\"<>?]+)\?[^\s'\"<>]*"), r"\1?[redacted]"),
    (re.compile(r"\beyJ[\w-]+\.[\w-]+(?:\.[\w-]*)?"), "[redacted]"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}"), r"\1 [redacted]"),
    (
        re.compile(
            r"(?i)([\w-]*(?:token|password|passwd|secret|cookie|authorization"
            r"|dsid|decryption_key|content_key)[\w-]*[\"']?\s*[:=]\s*)"
            r"(?:b?\"[^\"]*\"|b?'[^']*'|[^\s,;&)}\]]+)"
        ),
        r"\1[redacted]",
    ),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[email]"),
)


def redact(text: str) -> str:
    """Remove credentials, email addresses and the home folder's name."""
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text.replace(_HOME, "~") if len(_HOME) > 1 else text


class _Formatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


class _PrivateLogHandler(RotatingFileHandler):
    """Create the file on first use, readable only by its owner.

    A log that cannot be written must never break or clutter a download, so the
    first failure is reported once and logging then stops.
    """

    failed = False

    def _open(self):
        path = Path(self.baseFilename)
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        return os.fdopen(descriptor, "a", encoding="utf-8")

    def emit(self, record: logging.LogRecord) -> None:
        if not self.failed:
            super().emit(record)

    def handleError(self, record: logging.LogRecord) -> None:
        self.failed = True
        from .output import warning

        warning(f"Cannot write the log file {self.baseFilename}; continuing without it")


def configure(level: str, path: Path) -> None:
    """Send Gamdl's own log records to ``path``, replacing earlier settings."""
    shutdown()
    root = logging.getLogger(_ROOT)
    if level == "off":
        root.addHandler(logging.NullHandler())
        root.setLevel(logging.CRITICAL)
        return
    handler = _PrivateLogHandler(
        path, maxBytes=5_000_000, backupCount=3, encoding="utf-8", delay=True
    )
    handler.setFormatter(
        _Formatter("%(asctime)s %(levelname)-7s %(process)d %(name)s %(message)s")
    )
    root.addHandler(handler)
    root.setLevel(level.upper())


def shutdown() -> None:
    """Close the log; a later record would reopen it only after configure()."""
    root = logging.getLogger(_ROOT)
    for handler in root.handlers[:]:
        if isinstance(handler, (_PrivateLogHandler, logging.NullHandler)):
            root.removeHandler(handler)
            handler.close()
    root.setLevel(logging.NOTSET)


def active_log_path() -> Path | None:
    """The log file, once something has been written to it."""
    for handler in logging.getLogger(_ROOT).handlers:
        if isinstance(handler, _PrivateLogHandler) and not handler.failed:
            path = Path(handler.baseFilename)
            return path if path.is_file() else None
    return None

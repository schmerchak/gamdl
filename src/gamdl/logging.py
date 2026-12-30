"""Lightweight, quiet structlog integration for the reusable library.

Do not configure the global logging or structlog registries from a package import.
Host applications decide whether and where to display diagnostic logs.
"""

import logging

import structlog


_key_values = structlog.processors.KeyValueRenderer(key_order=["event"])


def _render(logger, name, event_dict):
    """Render fields as text, but let logging format exceptions itself."""
    exc_info = event_dict.pop("exc_info", None)
    message = _key_values(logger, name, event_dict)
    return (message,), {"exc_info": exc_info} if exc_info else {}


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a contextual logger backed by standard-library logging."""
    return structlog.wrap_logger(
        logging.getLogger(name),
        wrapper_class=structlog.stdlib.BoundLogger,
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.filter_by_level,
            _render,
        ],
    )

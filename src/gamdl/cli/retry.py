"""Retry whole tracks after temporary network and service failures."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace

from gamdl.download import DownloadFinalizationError, DownloadResult, MediaStatus
from gamdl.logging import get_logger

from .errors import is_transient, short_error

logger = get_logger(__name__)

RETRY_DELAYS = (5.0, 20.0)
MAX_DELAY = 120.0


async def download_with_retries(
    download: Callable[..., Awaitable[DownloadResult]],
    media,
    *,
    title: str,
    on_retry: Callable[[str], None] | None = None,
    **options,
) -> DownloadResult:
    """Call ``download``, waiting and trying again while failures look temporary.

    If the song was saved and only a later step failed, retry just that step and
    still report the song as downloaded.
    """
    saved: MediaStatus | None = None
    for delay in (*RETRY_DELAYS, None):
        try:
            result = await download(media, **options)
        except Exception as error:
            if delay is None or not is_transient(error):
                raise
            if isinstance(error, DownloadFinalizationError) and error.partial_result:
                saved = saved or error.partial_result.status
                options["overwrite"] = False
            wait = min(max(delay, getattr(error, "retry_after", None) or 0), MAX_DELAY)
            logger.warning(
                "track_retry",
                media_id=str(media.id),
                error_type=type(error).__name__,
                delay=wait,
            )
            if on_retry is not None:
                on_retry(f"{title}: {short_error(error)[0]}. Retrying in {wait:g} s")
            await asyncio.sleep(wait)
        else:
            return replace(result, status=saved) if saved else result
    raise AssertionError("unreachable")

"""Human-friendly expected errors and end-of-run exception diagnostics."""

from __future__ import annotations

import errno
import os
import sys
import traceback
from dataclasses import dataclass

import click
from rich.text import Text

from gamdl.api import (
    AppleStoreError,
    GamdlApiResponseError,
    GamdlAuthenticationError,
    GamdlRateLimitError,
    GamdlTransportError,
)
from gamdl.download import DownloadFinalizationError, TagResolutionError
from gamdl.drm import (
    DrmConfigurationError,
    DrmLicenseError,
    DrmMetadataError,
)
from gamdl.exceptions import GamdlError
from gamdl.logging import get_logger
from gamdl.media.exceptions import (
    MediaNotFoundError,
    MediaNotStreamableError,
    SelectionRequiredError,
    StreamManifestError,
    StreamNotAvailableError,
    UnsupportedMediaError,
)

from . import logs
from .logs import redact

logger = get_logger(__name__)


@dataclass(frozen=True)
class FailureTraceback:
    """An exception traceback captured before its worker exits."""

    label: str
    traceback: str


def capture_failure_traceback(label: str, error: Exception) -> FailureTraceback:
    """Capture the full Python traceback while the exception is available."""
    return FailureTraceback(label, "".join(traceback.format_exception(error)))


_STREAM_FAILURE = "Streaming request failed"


def is_transient(error: BaseException) -> bool:
    """Whether waiting and repeating the same request could succeed."""
    if isinstance(error, DownloadFinalizationError):
        return error.__cause__ is not None and is_transient(error.__cause__)
    if isinstance(error, (GamdlTransportError, GamdlRateLimitError)):
        return True
    if isinstance(error, GamdlApiResponseError):
        return error.status_code is not None and error.status_code >= 500
    return isinstance(error, OSError) and str(error).startswith(_STREAM_FAILURE)


def _file_error(error: OSError) -> tuple[str, bool]:
    """Explain a local file failure, naming the file when Python knows it."""
    if str(error).startswith("Streaming "):
        return "The media server connection failed", True
    where = f": {error.filename}" if error.filename else ""
    if error.errno in {errno.ENOSPC, errno.EDQUOT}:
        return f"The disk is full{where}", True
    if error.errno == errno.EROFS:
        return f"The disk is read-only{where}", True
    if isinstance(error, PermissionError):
        return f"No permission to write{where}", True
    if isinstance(error, FileNotFoundError):
        return f"File or folder not found (is its drive connected?){where}", True
    if error.errno in {errno.EIO, errno.ENXIO, errno.ENODEV, errno.ESTALE}:
        return f"The drive stopped responding{where}", True
    if error.errno is None:
        return "Unexpected download error", False
    return f"File error: {error.strerror}{where}", False


def print_failure_tracebacks(output, failures: list[FailureTraceback]) -> None:
    """Show diagnostics after all Rich progress displays have closed."""
    if not failures:
        return
    output.print(f"[bold red]Exception tracebacks ({len(failures)}):[/bold red]")
    for failure in failures:
        output.print(Text(f"  ✗ {failure.label}"))
        output.print(Text(redact(failure.traceback)))
    output.print(
        "[yellow]Known credentials and signed URLs were removed, but review "
        "tracebacks before sharing.[/yellow]"
    )


def short_error(error: Exception) -> tuple[str, bool]:
    if isinstance(error, SelectionRequiredError):
        return (
            "Interactive selection required (use --auto-select or run in a terminal)",
            True,
        )
    if isinstance(error, MediaNotStreamableError):
        return "Media is not streamable", True
    if isinstance(error, MediaNotFoundError):
        return "Media is unavailable in this storefront", True
    if isinstance(error, StreamNotAvailableError):
        # These resolver messages are static and safe to expose. Keep codec
        # failures generic rather than leaking stream URLs or manifest data.
        for prefix in (
            "No music-video HLS stream available",
            "No music-video HLS rendition matches",
            "Video rendition has no separate audio HLS track",
            "Library song has no playable catalog equivalent",
        ):
            if str(error).startswith(prefix):
                return str(error), True
        return "Requested codec or stream unavailable", True
    if isinstance(error, UnsupportedMediaError):
        return "Unsupported or unavailable media", True
    if isinstance(error, AppleStoreError):
        return str(error), True
    if isinstance(error, GamdlAuthenticationError):
        return "Authentication failed (check your Apple Music sign-in)", True
    if isinstance(error, GamdlRateLimitError):
        return "Apple Music rate limit reached", True
    if isinstance(error, DrmLicenseError):
        return "Unable to acquire or process decryption key", False
    if isinstance(error, DrmConfigurationError):
        known_configuration_errors = (
            "Supply either a CDM or a device path",
            "PlayReady requires a device path or CDM",
            "Required DRM backend or default device is not available",
            "PlayReady backend not installed",
            "Widevine backend not installed",
        )
        known = str(error).startswith(known_configuration_errors)
        return str(error) if known else "DRM backend configuration failed", known
    if isinstance(error, DrmMetadataError):
        known = str(error) == "No usable DRM initialization data for selected backend"
        return str(error) if known else "DRM initialization metadata invalid", known
    if isinstance(error, GamdlApiResponseError):
        # HTTP errors have a clear cause; malformed success payloads and
        # unexpected response shapes are diagnostics, not expected skips.
        status = error.status_code
        if status is not None and status >= 400:
            return f"Apple Music request failed (HTTP {status})", True
        return "Unexpected Apple Music API response", False
    if isinstance(error, GamdlTransportError):
        return "Network request failed", True
    if isinstance(error, StreamManifestError):
        supported_limits = (
            "Only completed HLS media playlists are supported",
            "Selected HLS playlist contains no media segments",
            "AES-128 HLS transport decryption is not supported",
            "HLS discontinuities are not supported",
            "HLS gap segments are not supported",
        )
        known = str(error) in supported_limits
        return str(error) if known else "Invalid HLS manifest", known
    if isinstance(error, TagResolutionError):
        known = error.__cause__ is None
        return str(error) if known else "Media metadata could not be resolved", known
    if isinstance(error, DownloadFinalizationError):
        cause = error.__cause__
        if (
            isinstance(cause, GamdlApiResponseError)
            and cause.status_code is not None
            and cause.status_code >= 400
        ):
            reason = f"Apple Music request failed (HTTP {cause.status_code})"
        elif isinstance(cause, GamdlAuthenticationError):
            reason = "authentication failed"
        elif isinstance(cause, GamdlTransportError):
            reason = "network request failed"
        elif isinstance(cause, PermissionError):
            reason = "permission denied"
        elif isinstance(cause, FileNotFoundError):
            reason = "file or directory not found"
        elif isinstance(cause, OSError) and cause.errno in {
            errno.ENOSPC,
            errno.EDQUOT,
        }:
            reason = "the disk is full"
        elif isinstance(cause, OSError):
            reason = "file I/O error"
        else:
            reason = "unexpected error"
        actions = {
            "lyrics": "save lyrics",
            "cover": "save artwork",
            "playlist": "update playlist",
            "database": "update database",
        }
        return (
            f"Media saved, but couldn't {actions.get(error.stage, 'finish media')}: {reason}",
            reason != "unexpected error",
        )
    if isinstance(error, FileExistsError):
        return "Output already exists", True
    if isinstance(error, GamdlError):
        return type(error).__name__.removeprefix("Gamdl").replace(
            "Error", " failed"
        ), False
    if isinstance(error, click.ClickException):
        return error.format_message(), True
    if isinstance(error, OSError):
        return _file_error(error)
    return "Unexpected download error", False


class CliCommand(click.Group):
    """Use a consistent Rich error renderer for Click parsing/usage errors."""

    def main(self, *args, **kwargs):
        standalone = kwargs.pop("standalone_mode", True)
        from .output import banner

        arguments = args[0] if args else kwargs.get("args")
        arguments = sys.argv[1:] if arguments is None else arguments
        # Shells evaluate this output while the user is typing a command.
        completing = "_GAMDL_COMPLETE" in os.environ or "completions" in arguments[:1]
        if not completing:
            banner()
        try:
            return super().main(*args, standalone_mode=False, **kwargs)
        except click.ClickException as exc:
            if not standalone:
                raise
            render_click_error(exc)
            raise SystemExit(exc.exit_code) from None
        except click.Abort:
            if not standalone:
                raise
            from .output import error

            error("Aborted")
            raise SystemExit(1) from None
        except Exception as exc:
            if not standalone:
                raise
            render_unexpected_error(exc)
            raise SystemExit(1) from None
        finally:
            logs.shutdown()


def render_unexpected_error(exc: Exception) -> None:
    """Report a failure no command handled, without a raw traceback."""
    from .output import error, info

    logger.error("unhandled_error", exc_info=exc)
    message, _ = short_error(exc)
    if message == "Unexpected download error":
        message = f"Unexpected error: {type(exc).__name__}: {redact(str(exc))}"
    error(message)
    if path := logs.active_log_path():
        info(f"Details: {path}")
    else:
        # Logging is off or impossible: this is the only place to show it.
        from .output import console

        trace = "".join(traceback.format_exception(exc))
        console(stderr=True).print(Text(redact(trace)))


def render_click_error(exc: click.ClickException) -> None:
    from .output import error

    error(exc.format_message())
    if isinstance(exc, click.UsageError):
        error("Run 'gamdl rip --help' to see available options.")

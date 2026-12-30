"""Terminal presentation of local library scans."""

from __future__ import annotations

from pathlib import Path

from rich.console import Console
from rich.markup import escape

from gamdl.local_library import LocalLibrary, ScanReport


def cache_path(database_path: str | None) -> Path | None:
    """Keep the disposable tag cache beside the media index."""
    if not database_path:
        return None
    return Path(database_path).expanduser().with_name("library-cache.sqlite3")


def scan_library(library: LocalLibrary, output: Console) -> ScanReport:
    """Scan with a live count, then report anything that was not covered."""
    with output.status("Checking your music library...") as status:

        def counted(files: int) -> None:
            if files % 100 == 0:
                status.update(f"Checking your music library... {files} files")

        report = library.refresh(counted)
    for path in report.unavailable:
        output.print(
            f"[yellow]![/yellow] Cannot read {escape(str(path))} (is its drive "
            "connected?). Songs there are not taken into account."
        )
    if report.unreadable:
        output.print(
            f"[yellow]![/yellow] {len(report.unreadable)} audio files have "
            "unreadable tags and were ignored"
        )
    if report.cloud_only:
        output.print(
            f"[yellow]![/yellow] {report.cloud_only} audio files are only in "
            "iCloud and were ignored"
        )
    return report

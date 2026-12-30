"""Move duplicate songs to the system Trash and tidy up what referred to them."""

from __future__ import annotations

import os
import shutil
import sqlite3
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .download.database import MediaDatabase
from .download.publication import publish_bytes
from .local_library import AUDIO_EXTENSIONS, LocalTrack
from .logging import get_logger

logger = get_logger(__name__)

LYRICS_EXTENSIONS = (".lrc", ".srt", ".ttml", ".txt")


@dataclass(frozen=True)
class Decision:
    """One reviewed group: the copy to keep and the copies to remove."""

    keep: LocalTrack
    remove: tuple[LocalTrack, ...]


@dataclass
class DedupeResult:
    trashed: list[LocalTrack] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    playlists_updated: int = 0

    @property
    def bytes_freed(self) -> int:
        return sum(track.size for track in self.trashed)


def trash(path: Path) -> None:
    """Use the platform's Trash; never fall back to permanent deletion."""
    from send2trash import send2trash

    send2trash(os.fspath(path))
    if os.path.lexists(path):
        raise OSError("the system did not move the file")


def remove_duplicates(
    decisions: Iterable[Decision],
    *,
    folders: Iterable[Path],
    database: MediaDatabase | None = None,
    move_to_trash: Callable[[Path], None] = trash,
) -> DedupeResult:
    """Trash the rejected copies, then repoint playlists at the kept ones."""
    result = DedupeResult()
    replacements: dict[str, Path] = {}
    for decision in decisions:
        for track in decision.remove:
            # The review may have taken a while. Never trash the last copy.
            if track.path == decision.keep.path or not decision.keep.unchanged():
                result.problems.append(
                    f"Kept {track.path}: the preferred copy changed or disappeared"
                )
                continue
            if not track.unchanged():
                if track.path.exists():
                    result.problems.append(
                        f"Kept {track.path}: it changed since the scan"
                    )
                else:
                    # Already removed elsewhere; still repair what pointed to it.
                    replacements[_path_key(track.path)] = decision.keep.path
                continue
            try:
                move_to_trash(track.path)
            except Exception as error:  # noqa: BLE001 - platform-specific failures
                logger.warning(
                    "trash_failed",
                    path=str(track.path),
                    error_type=type(error).__name__,
                )
                result.problems.append(
                    f"Kept {track.path}: could not move it to the Trash ({error})"
                )
                continue
            logger.info(
                "duplicate_trashed",
                path=str(track.path),
                kept=str(decision.keep.path),
            )
            result.trashed.append(track)
            replacements[_path_key(track.path)] = decision.keep.path
            _move_lyrics(track.path, decision.keep.path, move_to_trash, result.problems)
            if database is not None and track.path.is_relative_to(database.root):
                try:
                    database.remove(track.path)
                except (ValueError, sqlite3.Error) as error:
                    result.problems.append(f"Cannot update media index: {error}")
    if replacements:
        for folder in folders:
            for playlist in sorted(folder.rglob("*.m3u*")):
                if playlist.suffix.lower() not in {".m3u", ".m3u8"}:
                    continue
                try:
                    result.playlists_updated += _repoint(playlist, replacements)
                except (OSError, UnicodeError) as error:
                    result.problems.append(
                        f"Cannot update playlist {playlist}: {error}"
                    )
    return result


def _path_key(path: Path) -> str:
    # Playlists may spell a path through a symlink or, on macOS, with
    # differently composed accents than the directory listing.
    return unicodedata.normalize("NFC", str(path.parent.resolve() / path.name))


def _move_lyrics(
    removed: Path,
    kept: Path,
    move_to_trash: Callable[[Path], None],
    problems: list[str],
) -> None:
    """Hand orphaned lyrics to the kept song unless it already has its own."""
    if any(removed.with_suffix(ext).exists() for ext in AUDIO_EXTENSIONS):
        return
    for extension in LYRICS_EXTENSIONS:
        source, target = removed.with_suffix(extension), kept.with_suffix(extension)
        if not source.is_file():
            continue
        try:
            if os.path.lexists(target):
                move_to_trash(source)
            else:
                shutil.move(source, target)
        except Exception as error:  # noqa: BLE001 - the song itself is handled
            problems.append(f"Cannot move lyrics {source}: {error}")


def _repoint(playlist: Path, replacements: dict[str, Path]) -> bool:
    """Replace only the lines that name a removed file."""
    if playlist.is_symlink() or not playlist.is_file():
        return False
    original = playlist.read_bytes()
    lines = original.decode("utf-8").splitlines(keepends=True)
    changed = False
    for i, line in enumerate(lines):
        value = line.rstrip("\r\n")
        entry = value.removeprefix("\ufeff")
        if not entry or entry.startswith("#") or "://" in entry:
            continue
        old = Path(os.path.abspath(playlist.parent / entry))
        kept = replacements.get(_path_key(old))
        if kept is None:
            continue
        new = (
            str(kept)
            if Path(entry).is_absolute()
            else Path(os.path.relpath(kept, playlist.parent.resolve())).as_posix()
        )
        lines[i] = value[: len(value) - len(entry)] + new + line[len(value) :]
        changed = True
    if changed:
        publish_bytes("".join(lines).encode("utf-8"), playlist, overwrite="replace")
    return changed

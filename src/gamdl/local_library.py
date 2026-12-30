"""Find songs the user already owns, whatever program put them on disk.

Unlike ``MediaDatabase`` (files Gamdl downloaded, by catalog ID), this index
covers any tagged audio file in any folder. It performs no network requests and
never modifies media. Parsed tags are cached in SQLite by path, size and mtime;
the cache holds nothing that cannot be rebuilt by scanning again.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import struct
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .logging import get_logger

logger = get_logger(__name__)

AUDIO_EXTENSIONS = frozenset(
    {".m4a", ".mp3", ".flac", ".ogg", ".oga", ".opus", ".wav", ".aif", ".aiff", ".wma"}
)
DURATION_TOLERANCE = 3.0
_CACHE_VERSION = 1
_SURROUND_CODECS = frozenset({"ec-3", "ac-3", "ac-4"})
# macOS: file contents live in iCloud only; reading would download them.
_SF_DATALESS = 0x40000000

_FEATURING = re.compile(
    r"\s*[(\[]\s*(?:feat\.?|ft\.?|featuring|with)\s[^)\]]*[)\]]"
    r"|\s+(?:feat\.?|ft\.?|featuring)\s.*$",
    re.IGNORECASE,
)
_RELEASE_SUFFIX = re.compile(r"\s+-\s+(?:single|ep)\s*$", re.IGNORECASE)
_ARTIST_SEPARATOR = re.compile(r"\s*[,;&/]\s*|\s+and\s+", re.IGNORECASE)


def _normalize(value: str | None) -> str:
    """Ignore case, accents, punctuation and spacing, but never drop words."""
    if not value:
        return ""
    text = unicodedata.normalize("NFKD", value).casefold()
    # Only Latin-style accents: Japanese voicing marks distinguish words.
    text = "".join(c for c in text if not "\u0300" <= c <= "\u036f")
    text = unicodedata.normalize("NFC", text).replace("&", " and ")
    words = re.sub(r"[^\w]+|_", " ", text.replace("'", "").replace("’", "")).split()
    return " ".join(words) or value.strip().casefold()


def _title_key(value: str | None) -> str:
    return _normalize(_FEATURING.sub("", value)) if value else ""


def _album_key(value: str | None) -> str:
    return _normalize(_RELEASE_SUFFIX.sub("", value)) if value else ""


def _artist_names(value: str | None) -> frozenset[str]:
    if not value:
        return frozenset()
    names = _ARTIST_SEPARATOR.split(_FEATURING.sub("", value))
    return frozenset(key for name in names if (key := _normalize(name)))


@dataclass(frozen=True)
class TrackInfo:
    """What identifies one track of one release, from a file or the catalog."""

    title: str | None = None
    artist: str | None = None
    album: str | None = None
    album_artist: str | None = None
    track: int | None = None
    disc: int | None = None
    isrc: str | None = None
    duration: float | None = None
    explicit: bool | None = None
    title_id: str | None = None
    surround: bool = False

    @classmethod
    def from_catalog(
        cls, metadata: dict[str, Any], *, surround: bool = False
    ) -> TrackInfo:
        """Build from an Apple Music song resource without another request."""
        attributes = metadata.get("attributes") or {}
        milliseconds = attributes.get("durationInMillis")
        return cls(
            title=attributes.get("name"),
            artist=attributes.get("artistName"),
            album=attributes.get("albumName"),
            track=_integer(attributes.get("trackNumber")),
            disc=_integer(attributes.get("discNumber")),
            isrc=_isrc(attributes.get("isrc")),
            duration=milliseconds / 1000
            if isinstance(milliseconds, (int, float)) and milliseconds > 0
            else None,
            explicit={"explicit": True, "clean": False}.get(
                attributes.get("contentRating")
            ),
            title_id=str(metadata["id"]) if metadata.get("id") else None,
            surround=surround,
        )


@dataclass(frozen=True)
class LocalTrack:
    path: Path
    size: int
    mtime_ns: int
    info: TrackInfo
    codec: str = ""
    lossless: bool = False
    bitrate: float = 0
    bit_depth: int = 0
    sample_rate: int = 0

    def unchanged(self) -> bool:
        """Whether the scanned file is still there, with the same contents."""
        try:
            stat = self.path.stat()
        except OSError:
            return False
        return (stat.st_size, stat.st_mtime_ns) == (self.size, self.mtime_ns)

    @property
    def quality(self) -> str:
        name = {"mp4a": "AAC", "ec-3": "Atmos/E-AC-3"}.get(
            self.codec, self.codec.upper()
        )
        if self.lossless and self.sample_rate:
            return f"{name} {self.bit_depth or '?'}-bit/{self.sample_rate / 1000:g} kHz"
        return f"{name} {round(self.bitrate)} kbps" if self.bitrate else name


def same_track(a: TrackInfo, b: TrackInfo) -> bool:
    """Whether two descriptions are the same recording on the same release.

    Deliberately strict: a wrong "yes" skips a wanted download or offers a
    unique file for removal, while a wrong "no" only costs disk space.
    """
    if a.surround != b.surround:
        return False
    if a.explicit is not None and b.explicit is not None and a.explicit != b.explicit:
        return False
    lengths_known = a.duration is not None and b.duration is not None
    if lengths_known and abs(a.duration - b.duration) > DURATION_TOLERANCE:
        # Also keeps a truncated file from standing in for the complete song.
        return False
    if a.title_id and a.title_id == b.title_id:
        return True
    album = _album_key(a.album)
    if not album or album != _album_key(b.album):
        return False
    if a.isrc and b.isrc:
        return a.isrc == b.isrc
    title = _title_key(a.title)
    if not title or title != _title_key(b.title) or not _same_artist(a, b):
        return False
    if a.disc and b.disc and a.disc != b.disc:
        return False
    if a.track and b.track:
        return a.track == b.track
    return lengths_known


def _same_artist(a: TrackInfo, b: TrackInfo) -> bool:
    for left in (a.artist, a.album_artist):
        for right in (b.artist, b.album_artist):
            x, y = _artist_names(left), _artist_names(right)
            if x and y and (x <= y or y <= x):
                return True
    return False


def _integer(value: Any) -> int | None:
    try:
        return int(value) or None
    except (TypeError, ValueError):
        return None


def _isrc(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    code = re.sub(r"[^A-Za-z0-9]", "", value).upper()
    return code if len(code) == 12 else None


def _mp4_codec(path: Path) -> str | None:
    """Return the first track's sample format, such as ``ec-3`` for Atmos."""
    with path.open("rb") as stream:

        def boxes(end: int) -> Iterator[tuple[bytes, int]]:
            while stream.tell() + 8 <= end:
                start = stream.tell()
                size, name = struct.unpack(">I4s", stream.read(8))
                if size == 1:
                    size = struct.unpack(">Q", stream.read(8))[0]
                stop = start + size if size else end
                if size and size < 8 or stop > end:
                    return
                yield name, stop
                stream.seek(stop)

        end = path.stat().st_size
        for wanted in (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd"):
            stop = next((stop for name, stop in boxes(end) if name == wanted), None)
            if stop is None:
                return None
            end = stop
        entry = stream.read(16)
        return entry[12:16].decode("ascii", "replace").lower() or None


def read_track(path: Path, stat: os.stat_result) -> LocalTrack:
    """Read one file's tags; raises OSError/ValueError for unreadable audio."""
    from tinytag import TinyTag, TinyTagException

    try:
        data = TinyTag.get(path).as_dict()
    except TinyTagException as error:
        raise ValueError(str(error)) from error

    def first(name: str) -> Any:
        value = data.get(name)
        return value[0] if isinstance(value, list) and value else value

    match = re.search(r'codecs="([^".]+)', data.get("mime_type") or "")
    codec = match.group(1).lower() if match else ""
    if not codec and path.suffix.lower() == ".m4a":
        codec = _mp4_codec(path) or ""
    if not codec or codec.isdigit() or codec == "none":
        codec = path.suffix.lower().lstrip(".")
    duration = data.get("duration") or None
    advisory = str(first("rtng") or first("itunesadvisory") or "")
    return LocalTrack(
        path=path,
        size=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
        info=TrackInfo(
            title=first("title"),
            artist=first("artist"),
            album=first("album"),
            album_artist=first("albumartist"),
            track=_integer(first("track")),
            disc=_integer(first("disc")),
            isrc=_isrc(first("isrc")),
            duration=duration,
            explicit={"1": True, "4": True, "2": False}.get(advisory),
            title_id=str(first("cnid")) if first("cnid") else None,
            surround=codec in _SURROUND_CODECS,
        ),
        codec=codec,
        lossless=bool(data.get("is_lossless")),
        bitrate=data.get("bitrate")
        or (stat.st_size * 8 / duration / 1000 if duration else 0),
        bit_depth=data.get("bitdepth") or 0,
        sample_rate=data.get("samplerate") or 0,
    )


@dataclass
class ScanReport:
    files: int = 0
    unavailable: list[Path] = field(default_factory=list)
    unreadable: list[Path] = field(default_factory=list)
    cloud_only: int = 0


class LocalLibrary:
    """Audio files under a set of folders, searchable by track identity."""

    def __init__(
        self, folders: Iterable[str | Path], *, cache_path: Path | None = None
    ) -> None:
        resolved = dict.fromkeys(Path(f).expanduser().resolve() for f in folders)
        # A folder inside another configured folder is already covered.
        self.folders = [
            folder
            for folder in resolved
            if not any(folder != o and folder.is_relative_to(o) for o in resolved)
        ]
        self.cache_path = cache_path
        self.tracks: dict[Path, LocalTrack] = {}
        self._albums: dict[str, list[LocalTrack]] = defaultdict(list)
        self._ids: dict[str, list[LocalTrack]] = defaultdict(list)

    def refresh(self, on_file: Callable[[int], None] | None = None) -> ScanReport:
        """Scan every folder, re-reading only new or changed files."""
        report = ScanReport()
        self.tracks.clear()
        self._albums.clear()
        self._ids.clear()
        with closing(self._open_cache()) as cache:
            for folder in self.folders:
                self._scan_folder(folder, cache, report, on_file)
            cache.commit()
        logger.info(
            "library_scanned",
            folders=len(self.folders),
            files=report.files,
            unreadable=len(report.unreadable),
            unavailable=[str(path) for path in report.unavailable],
        )
        return report

    def _scan_folder(
        self,
        folder: Path,
        cache: sqlite3.Connection,
        report: ScanReport,
        on_file: Callable[[int], None] | None,
    ) -> None:
        if not folder.is_dir():
            # Keep cached rows: a reconnected drive then needs no full rescan.
            report.unavailable.append(folder)
            return
        prefix = str(folder).rstrip(os.sep) + os.sep
        known = {
            row[0]: row[1:]
            for row in cache.execute(
                "SELECT path, size, mtime_ns, data FROM files "
                "WHERE substr(path, 1, ?) = ?",
                (len(prefix), prefix),
            )
        }
        errors: list[OSError] = []
        seen: set[str] = set()
        for path in _audio_files(folder, errors):
            try:
                stat = path.stat()
            except OSError:
                continue  # Deleted or renamed while scanning.
            key = str(path)
            seen.add(key)
            report.files += 1
            if on_file is not None:
                on_file(report.files)
            old = known.get(key)
            if old is not None and old[:2] == (stat.st_size, stat.st_mtime_ns):
                track = _decode(path, stat, old[2])
            elif getattr(stat, "st_flags", 0) & _SF_DATALESS:
                report.cloud_only += 1
                continue
            else:
                try:
                    track = read_track(path, stat)
                except Exception as error:  # noqa: BLE001 - arbitrary damaged files
                    logger.warning(
                        "file_unreadable", path=key, error_type=type(error).__name__
                    )
                    track = None
                cache.execute(
                    "INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?)",
                    (key, stat.st_size, stat.st_mtime_ns, _encode(track)),
                )
                if report.files % 500 == 0:
                    cache.commit()
            if track is None:
                report.unreadable.append(path)
            else:
                self._add(track)
        for error in errors:
            logger.warning("folder_unreadable", path=str(error.filename))
            report.unavailable.append(Path(error.filename or folder))
        if not errors:
            cache.executemany(
                "DELETE FROM files WHERE path = ?",
                [(key,) for key in known.keys() - seen],
            )

    def _add(self, track: LocalTrack) -> None:
        self.tracks[track.path] = track
        if album := _album_key(track.info.album):
            self._albums[album].append(track)
        if track.info.title_id:
            self._ids[track.info.title_id].append(track)

    def find(self, wanted: TrackInfo) -> LocalTrack | None:
        """Return an owned copy that still exists, preferring the best one."""
        candidates = {
            track.path: track
            for track in (
                *self._ids.get(wanted.title_id or "", ()),
                *self._albums.get(_album_key(wanted.album), ()),
            )
        }
        matches = [t for t in candidates.values() if same_track(wanted, t.info)]
        matches.sort(key=quality_rank, reverse=True)
        return next((track for track in matches if track.unchanged()), None)

    def duplicate_groups(self) -> list[list[LocalTrack]]:
        """Group copies of one track, best quality first.

        Every pair in a group matches. Without that, an untagged copy could
        link the explicit and clean versions of a song into one group.
        """
        groups: list[list[LocalTrack]] = []
        for tracks in self._albums.values():
            inodes: set[tuple[int, int]] = set()
            album: list[list[LocalTrack]] = []
            for track in sorted(tracks, key=quality_rank, reverse=True):
                try:
                    stat = track.path.stat()
                except OSError:
                    continue
                if (stat.st_dev, stat.st_ino) in inodes:
                    continue  # Hard links share storage; removing one saves nothing.
                inodes.add((stat.st_dev, stat.st_ino))
                for group in album:
                    if all(same_track(track.info, other.info) for other in group):
                        group.append(track)
                        break
                else:
                    album.append([track])
            groups.extend(group for group in album if len(group) > 1)
        return sorted(groups, key=lambda group: str(group[0].path).casefold())

    def _open_cache(self) -> sqlite3.Connection:
        if self.cache_path is not None:
            for attempt in range(2):
                connection = None
                try:
                    self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                    connection = sqlite3.connect(self.cache_path, timeout=10)
                    return _prepare_cache(connection)
                except (OSError, sqlite3.Error) as error:
                    logger.warning(
                        "library_cache_unusable", error_type=type(error).__name__
                    )
                    if connection is not None:
                        connection.close()
                    if attempt or isinstance(error, sqlite3.OperationalError):
                        break  # Locked or read-only: leave the file alone.
                    if isinstance(error, sqlite3.DatabaseError):
                        self.cache_path.unlink(missing_ok=True)
        return _prepare_cache(sqlite3.connect(":memory:"))


def quality_rank(track: LocalTrack) -> tuple:
    """Sort key: lossless resolution, then codec-adjusted bitrate, then tags."""
    efficiency = {"mp4a": 1.3, "vorbis": 1.3, "ogg": 1.3, "opus": 1.6}
    return (
        track.lossless,
        track.bit_depth if track.lossless else 0,
        track.sample_rate if track.lossless else 0,
        0 if track.lossless else track.bitrate * efficiency.get(track.codec, 1),
        track.info.title_id is not None,
        track.info.isrc is not None,
        -len(str(track.path)),
        str(track.path),
    )


def _audio_files(folder: Path, errors: list[OSError]) -> Iterator[Path]:
    for directory, names, files in os.walk(folder, onerror=errors.append):
        # Hidden folders include .Trashes; gamdl-* holds unfinished downloads.
        names[:] = sorted(n for n in names if not n.startswith((".", "gamdl-")))
        for name in sorted(files):
            path = Path(directory, name)
            # macOS writes "._Song.mp3" companions on non-Apple filesystems.
            if (
                path.suffix.lower() in AUDIO_EXTENSIONS
                and not name.startswith(".")
                and not path.is_symlink()
            ):
                yield path


def _prepare_cache(connection: sqlite3.Connection) -> sqlite3.Connection:
    if connection.execute("PRAGMA user_version").fetchone()[0] != _CACHE_VERSION:
        connection.execute("DROP TABLE IF EXISTS files")
        connection.execute(f"PRAGMA user_version = {_CACHE_VERSION}")
    connection.execute(
        "CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, "
        "size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, data TEXT)"
    )
    return connection


def _encode(track: LocalTrack | None) -> str | None:
    if track is None:
        return None
    data = asdict(track)
    for name in ("path", "size", "mtime_ns"):
        del data[name]
    return json.dumps(data, ensure_ascii=False)


def _decode(path: Path, stat: os.stat_result, data: str | None) -> LocalTrack | None:
    if data is None:
        return None
    values = json.loads(data)
    info = TrackInfo(**values.pop("info"))
    return LocalTrack(path, stat.st_size, stat.st_mtime_ns, info, **values)

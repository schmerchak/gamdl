"""Human descriptions and allowed values for every YAML setting."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from gamdl.media import (
    CoverFormat,
    LyricsFormat,
    MusicVideoCodec,
    SongCodec,
    UploadedVideoQuality,
)
from gamdl.media.constants import ARTIST_AUTO_SELECT_NAMES, LIBRARY_AUTO_SELECT_NAMES

from ..logs import LOG_LEVELS
from ..options import TAG_NAMES
from .models import AppConfig

SECTIONS = {
    "output": "Files and folders",
    "library": "Songs you already own",
    "download": "Downloads and codecs",
    "auth": "Account and region",
    "database": "Media index",
    "search": "Search",
    "ui": "Interface",
    "logging": "Log file",
}

_SONG_CODECS = tuple(c.value for c in SongCodec)
_VIDEO_CODECS = tuple(c.value for c in MusicVideoCodec)
_LYRICS = tuple(f.value for f in LyricsFormat)

CHOICES: dict[str, tuple[str, ...]] = {
    "auth.drm_fallback": ("auto", "widevine", "playready"),
    "download.song_codec": _SONG_CODECS,
    "download.song_codec_priority": _SONG_CODECS,
    "download.music_video_codec": _VIDEO_CODECS,
    "download.music_video_codec_priority": _VIDEO_CODECS,
    "download.uploaded_video_quality": tuple(q.value for q in UploadedVideoQuality),
    "download.artist_auto_select": (*ARTIST_AUTO_SELECT_NAMES, "all"),
    "download.library_auto_select": (*LIBRARY_AUTO_SELECT_NAMES, "all"),
    "output.music_video_container": ("m4v", "mp4"),
    "output.exclude_tags": TAG_NAMES,
    "output.cover_format": tuple(f.value for f in CoverFormat),
    "output.lyrics_file_format": _LYRICS,
    "output.embedded_lyrics_format": _LYRICS,
    "search.api": ("apple-music", "itunes"),
    "logging.level": LOG_LEVELS,
}

HELP: dict[str, str] = {
    "auth.storefront": "Two-letter country code; unset uses your account's country",
    "auth.language": "Language for titles and metadata, such as en-US",
    "auth.drm_fallback": "Which fallback device type to use",
    "auth.disable_kotone": "Use only the fallback device for protected streams",
    "auth.widevine_device_path": "Widevine device file",
    "auth.playready_device_path": "PlayReady device file",
    "auth.apple_auth_path": "Apple Account file; unset uses the default",
    "download.overwrite": "Replace existing files instead of skipping them",
    "download.use_album_date": "Tag songs with the album's release date",
    "download.segment_concurrency": "Parallel requests for each track",
    "download.concurrent_downloads": "Tracks downloaded at the same time",
    "download.song_codec": "Always use this codec; unset uses the priority list",
    "download.song_codec_priority": "Song codecs to try, first choice first",
    "download.music_video_codec": "Always use this codec; unset uses the priority list",
    "download.music_video_codec_priority": "Video codecs to try, first choice first",
    "download.max_height": "Highest video resolution, in pixels",
    "download.uploaded_video_quality": "Quality of uploaded videos; unset picks the best",
    "download.fail_fast": "Stop everything after the first error",
    "download.artist_auto_select": "What to take from artist links without asking",
    "download.library_auto_select": "What to take from your library without asking",
    "output.directory": "Where downloaded music is saved",
    "output.temp_path": "Folder for unfinished files; unset uses the music folder",
    "output.music_video_container": "File type for music videos",
    "output.no_tag": "Do not write any tags",
    "output.exclude_tags": "Tags to leave out",
    "output.save_cover": "Save artwork as a separate file",
    "output.cover_format": "Artwork file format",
    "output.embedded_cover_size": "Embedded artwork size in pixels, or max",
    "output.file_cover_size": "Separate artwork size in pixels, or max",
    "output.no_lyrics_file": "Do not save lyrics as separate files",
    "output.lyrics_file_format": "Format of separate lyrics files",
    "output.embedded_lyrics_format": "Format of lyrics inside songs",
    "output.date_tag_template": "Release date format (strftime)",
    "output.save_playlist": "Create an M3U file for each playlist",
    "output.album_folder_template": "Folder for albums",
    "output.compilation_folder_template": "Folder for compilations",
    "output.no_album_folder_template": "Folder for songs without an album",
    "output.playlist_folder_template": "Folder for playlist files",
    "output.single_disc_file_template": "File name on single-disc albums",
    "output.multi_disc_file_template": "File name on multi-disc albums",
    "output.no_album_file_template": "File name for songs without an album",
    "output.playlist_file_template": "File name for playlists",
    "output.truncate": "Longest allowed file or folder name; unset for no limit",
    "database.disabled": "Do not keep an index of downloaded files",
    "database.save_metadata": "Also store tags in the index",
    "database.path": "Index file",
    "ui.no_progress": "Hide progress bars",
    "ui.max_visible_tracks": "Tracks shown at once while downloading",
    "ui.no_tracebacks": "Hide technical details of unexpected errors",
    "search.api": "Which catalog to search",
    "library.paths": "Other folders with music you own; never modified by downloads",
    "library.download_owned": "Download songs even if you already have them",
    "logging.level": "How much detail to record; off disables the log",
    "logging.path": "Log file; unset uses logs/gamdl.log beside the config",
}


@dataclass(frozen=True)
class Setting:
    section: str
    key: str
    default: Any

    @property
    def name(self) -> str:
        return f"{self.section}.{self.key}"

    @property
    def title(self) -> str:
        return self.key.replace("_", " ").capitalize()

    @property
    def help(self) -> str:
        return HELP[self.name]

    @property
    def choices(self) -> tuple[str, ...]:
        return CHOICES.get(self.name, ())

    def parse(self, text: str) -> Any:
        """Convert typed text; validation of the result happens separately."""
        text = text.strip()
        if not text and self.default is None:
            return None
        whole_number = isinstance(self.default, int) or self.name == "output.truncate"
        if whole_number and text.isdigit():
            return int(text)
        return text


def settings(section: str) -> list[Setting]:
    defaults = asdict(AppConfig())[section]
    return [Setting(section, key, value) for key, value in defaults.items()]

"""Recognizing songs the user already owns, using real audio files."""

import os
import shutil
import subprocess
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

from gamdl.download import Downloader, MediaDatabase, MediaStatus, PathFormatter
from gamdl.local_library import LocalLibrary, TrackInfo, same_track
from gamdl.media import MediaSource, Song, SongCodec

SONG = TrackInfo(
    title="Song",
    artist="Band",
    album="LP",
    track=3,
    disc=1,
    isrc="USABC1234567",
    duration=2.0,
)


def make_audio(path: Path, *, codec="flac", seconds=2, isrc="USABC1234567", **tags):
    path.parent.mkdir(parents=True, exist_ok=True)
    values = {
        "title": "Song",
        "artist": "Band",
        "album": "LP",
        "track": "3/10",
        "disc": "1/1",
        "TSRC" if path.suffix == ".mp3" else "ISRC": isrc,
        **tags,
    }
    arguments = [
        item
        for key, value in values.items()
        if value is not None
        for item in ("-metadata", f"{key}={value}")
    ]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=d={seconds}"]
        + ["-c:a", codec, *arguments, str(path)],
        check=True,
    )
    return path


class SameTrackTests(unittest.TestCase):
    def test_equivalent_spellings_match(self):
        base = replace(SONG, isrc=None)
        for change in (
            {"title": "SONG"},
            {"title": "Song (feat. Guest)"},
            {"title": "Söng"},
            {"artist": "Band feat. Guest"},
            {"artist": "Band & Friend"},
            {"artist": "Guest", "album_artist": "Band"},
            {"album": "LP - Single"},
            {"track": None},
            {"disc": None},
            {"duration": 4.5},
        ):
            with self.subTest(change):
                self.assertTrue(same_track(base, replace(base, **change)))

    def test_uncertain_or_different_tracks_do_not_match(self):
        base = replace(SONG, isrc=None)
        for change in (
            {"title": "Song (Live)"},
            {"title": "Song (Remastered)"},
            {"artist": "Other"},
            {"album": "LP (Deluxe Edition)"},
            {"album": None},
            {"track": 4},
            {"disc": 2},
            {"duration": 60.0},
            {"surround": True},
            {"track": None, "duration": None},
        ):
            with self.subTest(change):
                self.assertFalse(same_track(base, replace(base, **change)))

    def test_isrc_decides_within_one_album_but_not_across_albums(self):
        self.assertTrue(same_track(SONG, replace(SONG, title="Canción", track=9)))
        self.assertFalse(same_track(SONG, replace(SONG, isrc="USABC7654321")))
        self.assertFalse(same_track(SONG, replace(SONG, album="Greatest Hits")))

    def test_explicit_and_clean_versions_differ(self):
        explicit = replace(SONG, isrc=None, explicit=True)
        self.assertFalse(same_track(explicit, replace(explicit, explicit=False)))
        self.assertTrue(same_track(explicit, replace(explicit, explicit=None)))

    def test_catalog_id_matches_retagged_file_but_not_a_truncated_one(self):
        ours = replace(SONG, title_id="42")
        renamed = TrackInfo(title="My title", title_id="42", duration=2.0)
        self.assertTrue(same_track(ours, renamed))
        self.assertFalse(same_track(ours, replace(renamed, duration=20.0)))

    def test_symbols_only_titles_are_compared_literally(self):
        a = replace(SONG, isrc=None, title="???")
        self.assertTrue(same_track(a, a))
        self.assertFalse(same_track(a, replace(a, title="!!!")))


class LocalLibraryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.music = self.root / "music"
        self.cache = self.root / "cache.sqlite3"

    def library(self, *folders):
        library = LocalLibrary(folders or (self.music,), cache_path=self.cache)
        return library, library.refresh()

    def test_common_formats_are_recognized(self):
        for name, codec in (
            ("a.flac", "flac"),
            ("a.mp3", "libmp3lame"),
            ("a.m4a", "aac"),
            ("b.m4a", "alac"),
            ("a.opus", "libopus"),
        ):
            with self.subTest(name):
                shutil.rmtree(self.music, ignore_errors=True)
                path = make_audio(self.music / name, codec=codec)
                self.assertEqual(self.library()[0].find(SONG).path, path)

    def test_surround_mix_does_not_stand_in_for_stereo(self):
        make_audio(self.music / "a.mp4", codec="eac3")
        (self.music / "a.mp4").rename(self.music / "a.m4a")
        library, _ = self.library()
        (track,) = library.tracks.values()
        self.assertEqual(track.codec, "ec-3")
        self.assertTrue(track.info.surround)

    def test_cache_avoids_rereading_and_notices_outside_changes(self):
        path = make_audio(self.music / "a.flac")
        self.library()
        with patch("gamdl.local_library.read_track") as read:
            library, _ = self.library()
            read.assert_not_called()
        self.assertIsNotNone(library.find(SONG))

        moved = self.music / "renamed" / "x.flac"
        moved.parent.mkdir()
        path.rename(moved)
        self.assertIsNone(library.find(SONG))  # Stale result is not trusted.
        self.assertEqual(self.library()[0].find(SONG).path, moved)

        make_audio(moved, title="Different", isrc="USABC7654321")
        self.assertIsNone(self.library()[0].find(SONG))

    def test_disconnected_folder_is_reported_and_its_cache_kept(self):
        make_audio(self.music / "a.flac")
        self.library()
        self.music.rename(self.root / "elsewhere")
        library, report = self.library()
        self.assertEqual(report.unavailable, [self.music])
        self.assertIsNone(library.find(SONG))
        (self.root / "elsewhere").rename(self.music)
        with patch("gamdl.local_library.read_track") as read:
            self.assertIsNotNone(self.library()[0].find(SONG))
            read.assert_not_called()

    def test_damaged_hidden_and_partial_files_are_harmless(self):
        make_audio(self.music / "good.flac")
        (self.music / "bad.flac").write_bytes(b"fLaC broken")
        (self.music / "empty.mp3").touch()
        (self.music / "._good.flac").write_bytes(b"AppleDouble")
        (self.music / "gamdl-tmp").mkdir()
        shutil.copy(self.music / "good.flac", self.music / "gamdl-tmp" / "part.flac")
        library, report = self.library()
        self.assertEqual(report.files, 3)
        self.assertIsNotNone(library.find(SONG))

    def test_damaged_cache_is_rebuilt(self):
        make_audio(self.music / "a.flac")
        self.cache.write_bytes(b"this is not a database" * 100)
        self.assertIsNotNone(self.library()[0].find(SONG))
        with patch("gamdl.local_library.read_track") as read:
            self.library()
            read.assert_not_called()

    def test_symlinked_and_nested_folders_are_scanned_once(self):
        make_audio(self.music / "sub" / "a.flac")
        link = self.root / "link"
        link.symlink_to(self.music, target_is_directory=True)
        library, report = self.library(link, self.music, self.music / "sub")
        self.assertEqual(library.folders, [self.music])
        self.assertEqual(report.files, 1)

    def test_duplicate_groups_put_best_first_and_need_every_pair_to_match(self):
        mp3 = make_audio(self.music / "a.mp3", codec="libmp3lame")
        flac = make_audio(self.music / "a.flac")
        make_audio(self.music / "hits.flac", album="Greatest Hits")
        os.link(flac, self.music / "hardlink.flac")
        (group,) = self.library()[0].duplicate_groups()
        self.assertEqual(len(group), 2)
        self.assertTrue(group[0].lossless)
        self.assertEqual(group[1].path, mp3)

        # A copy without ISRC matches both others, which differ from each other.
        shutil.rmtree(self.music)
        make_audio(self.music / "1.flac", isrc="USABC1111111")
        make_audio(self.music / "2.flac", isrc="USABC2222222")
        make_audio(self.music / "3.mp3", codec="libmp3lame", isrc=None)
        (group,) = self.library()[0].duplicate_groups()
        self.assertEqual(len(group), 2)


class OwnedDownloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.output = self.root / "output"
        self.output.mkdir()
        self.owned = make_audio(self.root / "cds" / "03.flac")
        self.song = Song.from_metadata(
            {
                "id": "42",
                "type": "songs",
                "attributes": {
                    "name": "Song",
                    "artistName": "Band",
                    "albumName": "LP",
                    "trackNumber": 3,
                    "discNumber": 1,
                    "isrc": "USABC1234567",
                    "durationInMillis": 2000,
                },
            },
            api=Mock(),
        )
        self.library = LocalLibrary((self.output, self.root / "cds"))
        self.library.refresh()
        self.database = MediaDatabase(self.root / "db.sqlite3", root=self.output)
        self.downloader = Downloader(
            path_formatter=PathFormatter(self.output),
            database=self.database,
            local_library=self.library,
        )

    async def test_owned_song_is_skipped_without_touching_its_folder(self):
        playlist = self.output / "list.m3u8"
        self.song.source = MediaSource("playlist_tracks", "pl", 0, None)
        result = await self.downloader.download(
            self.song,
            codec_priority=[SongCodec.ALAC],
            save_cover=True,
            save_lyrics=True,
            playlist_path=playlist,
        )
        self.assertEqual(result.status, MediaStatus.SKIPPED)
        self.assertTrue(result.already_owned)
        self.assertEqual(result.path, self.owned)
        self.assertEqual(list(self.owned.parent.iterdir()), [self.owned])
        self.assertFalse(self.database.path.exists())
        self.assertIn("../cds/03.flac", playlist.read_text())

    async def test_song_is_downloaded_when_ownership_is_not_established(self):
        class Started(Exception):
            pass

        self.downloader.tag_resolver.get_tags = AsyncMock(side_effect=Started)
        self.song.is_uploaded = AsyncMock(return_value=False)
        for options in (
            {"overwrite": True},
            {"codec": SongCodec.ATMOS},
            {"codec": SongCodec.AAC_BINAURAL},
        ):
            with self.subTest(options), self.assertRaises(Started):
                await self.downloader.download(self.song, **options)
        self.owned.unlink()  # Deleted by the user while the run is in progress.
        with self.assertRaises(Started):
            await self.downloader.download(self.song)


class SymlinkedRootTests(unittest.TestCase):
    def test_index_accepts_the_configured_spelling_of_the_root(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            real = root / "drive"
            real.mkdir()
            link = root / "Music"
            link.symlink_to(real, target_is_directory=True)
            (link / "a.m4a").write_bytes(b"audio")
            database = MediaDatabase(root / "db.sqlite3", root=link)
            database.index_file(link / "a.m4a", "songs", "1")
            self.assertIsNotNone(database.get(real / "a.m4a"))
            found = database.find_by_media_id("songs", "1", root=link)
            self.assertEqual(found["path"], str(link / "a.m4a"))
            (record,) = database.local_records(link)
            self.assertEqual(record["path"], str(link / "a.m4a"))
            (real / "b.m4a").symlink_to(real / "a.m4a")
            with self.assertRaisesRegex(ValueError, "Symlinked"):
                database.encode_path(link / "b.m4a")
            self.assertTrue(database.remove(link / "a.m4a"))

"""Moving duplicate songs to the Trash without losing anything."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from click.testing import CliRunner

from gamdl.cli.main import main
from gamdl.dedupe import Decision, remove_duplicates
from gamdl.download import MediaDatabase
from gamdl.local_library import LocalLibrary
from tests.test_local_library import make_audio


class DedupeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.music = self.root / "music"
        self.bin = self.root / "trash"
        self.bin.mkdir()
        self.flac = make_audio(self.music / "LP" / "03 Song.flac")
        self.mp3 = make_audio(self.music / "old" / "song.mp3", codec="libmp3lame")
        self.config = self.root / "config.yml"
        self.database = self.root / "db.sqlite3"
        self.config.write_text(
            yaml.safe_dump(
                {
                    "output": {"directory": str(self.music)},
                    "database": {"path": str(self.database)},
                }
            )
        )

    def trash(self, path):
        Path(path).rename(self.bin / Path(path).name)

    def decide(self):
        library = LocalLibrary((self.music,))
        library.refresh()
        return [Decision(g[0], tuple(g[1:])) for g in library.duplicate_groups()]

    def remove(self, decisions, **options):
        options.setdefault("move_to_trash", self.trash)
        return remove_duplicates(decisions, folders=(self.music,), **options)

    def run_cli(self, *args, input=None, terminal=True):
        with (
            patch("gamdl.cli.commands.dedupe.interactive", return_value=terminal),
            patch("send2trash.send2trash", side_effect=self.trash),
        ):
            return CliRunner().invoke(
                main, ["--config", str(self.config), "dedupe", *args], input=input
            )

    def test_playlists_index_and_lyrics_follow_the_kept_copy(self):
        lyrics = self.mp3.with_suffix(".lrc")
        lyrics.write_text("[00:01.00]words")
        playlist = self.music / "Playlists" / "mix.m3u8"
        playlist.parent.mkdir()
        original = (
            "\ufeff#EXTM3U\r\n#PLAYLIST:Mix\r\n../old/song.mp3\r\n"
            "../gone.mp3\r\nhttps://example.com/x\r\n"
        )
        playlist.write_bytes(original.encode())
        database = MediaDatabase(self.database, root=self.music)
        database.index_file(self.mp3, "songs", "42")
        result = self.remove(self.decide(), database=database)
        self.assertEqual(result.problems, [])
        self.assertEqual([t.path for t in result.trashed], [self.mp3])
        self.assertEqual(
            playlist.read_bytes().decode(),
            original.replace("../old/song.mp3", "../LP/03 Song.flac"),
        )
        self.assertIsNone(database.get(self.mp3))
        self.assertTrue(self.flac.with_suffix(".lrc").is_file())

    def test_nothing_is_removed_when_the_kept_copy_disappears(self):
        decisions = self.decide()
        self.flac.unlink()
        result = self.remove(decisions)
        self.assertTrue(self.mp3.exists())
        self.assertIn("preferred copy changed", result.problems[0])

    def test_changed_or_already_deleted_extra(self):
        decisions = self.decide()
        with self.mp3.open("ab") as stream:
            stream.write(b"edited")
        self.assertIn("changed since", self.remove(decisions).problems[0])
        self.assertTrue(self.mp3.exists())
        self.mp3.unlink()
        result = self.remove(decisions)
        self.assertEqual((result.problems, result.trashed), ([], []))

    def test_failed_trash_keeps_the_file(self):
        def fail(path):
            raise OSError("no Trash on this volume")

        result = self.remove(self.decide(), move_to_trash=fail)
        self.assertTrue(self.mp3.exists())
        self.assertIn("no Trash on this volume", result.problems[0])

    def test_confirmation_choices(self):
        for arguments, answer, terminal in (
            (["--dry-run"], None, True),
            ([], "n\n", True),
            ([], None, False),
            ([], "r\ns\n", True),
        ):
            with self.subTest(arguments=arguments, answer=answer):
                result = self.run_cli(*arguments, input=answer, terminal=terminal)
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertIn("1 extra copy", result.output)
                self.assertTrue(self.mp3.exists())
        result = self.run_cli(input="r\n2\n")  # Prefer the MP3 instead.
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(self.mp3.exists())
        self.assertFalse(self.flac.exists())
        self.assertIn("No duplicates", self.run_cli().output)

    def test_yes_works_without_a_terminal(self):
        result = self.run_cli("--yes", terminal=False)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue((self.bin / "song.mp3").exists())
        self.assertTrue(self.flac.exists())

    def test_unavailable_folder_is_an_error_not_an_empty_library(self):
        result = self.run_cli("--directory", str(self.root / "missing"))
        self.assertEqual(result.exit_code, 1)
        self.assertIn("drive", result.output)

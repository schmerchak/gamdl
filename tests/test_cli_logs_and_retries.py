"""Diagnostic log privacy, readable failures and automatic retries."""

import errno
import logging
import stat
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

from click.testing import CliRunner

from gamdl.api.exceptions import (
    GamdlApiResponseError,
    GamdlAuthenticationError,
    GamdlRateLimitError,
    GamdlTransportError,
)
from gamdl.cli import logs
from gamdl.cli.errors import is_transient, short_error
from gamdl.cli.main import main
from gamdl.cli.retry import download_with_retries
from gamdl.download import DownloadFinalizationError, DownloadResult, MediaStatus
from gamdl.logging import get_logger


class LogTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.addCleanup(logs.shutdown)
        self.root = Path(temporary.name)
        self.path = self.root / "logs" / "gamdl.log"

    def test_credentials_are_removed_but_context_remains(self):
        for text, secret, kept in (
            ("GET https://cdn.example/a.m4a?sig=S3CRET&x=1 ok", "S3CRET", "a.m4a"),
            ("Authorization: Bearer abcdefgh12345", "abcdefgh12345", "Authorization"),
            ("media-user-token=S3CRET next", "S3CRET", "next"),
            ("{'password': 'my S3CRET pass', 'id': 5}", "S3CRET", "'id': 5"),
            ('{"decryption_key": "00ffS3CRET"}', "S3CRET", "decryption_key"),
            ("jwt eyJhbGci.eyJzdWIi.c2ln end", "eyJzdWIi", "end"),
            ("signed in as someone@example.com now", "someone", "now"),
            (f"open {Path.home()}/Music/a.m4a", str(Path.home()), "~/Music/a.m4a"),
        ):
            with self.subTest(text):
                result = logs.redact(text)
                self.assertNotIn(secret, result)
                self.assertIn(kept, result)

    def test_file_is_private_redacted_and_created_on_first_use(self):
        logs.configure("info", self.path)
        self.assertFalse(self.path.exists())
        self.assertIsNone(logs.active_log_path())
        logger = get_logger("gamdl.test")
        logger.debug("hidden_event")
        try:
            raise ValueError("https://cdn.example/x?token=S3CRET")
        except ValueError:
            logger.error("shown_event", exc_info=True)
        text = self.path.read_text()
        self.assertIn("shown_event", text)
        self.assertIn("Traceback", text)
        self.assertNotIn("S3CRET", text)
        self.assertNotIn("hidden_event", text)
        self.assertEqual(logs.active_log_path(), self.path)
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_unwritable_log_warns_once_and_does_not_raise(self):
        (self.root / "logs").write_text("a file, not a folder")
        logs.configure("info", self.path)
        with patch("gamdl.cli.output.warning") as warning:
            for _ in range(3):
                get_logger("gamdl.test").error("event")
        warning.assert_called_once()
        self.assertIsNone(logs.active_log_path())

    def test_off_writes_nothing_and_shutdown_restores_the_logger(self):
        before = logging.getLogger("gamdl").handlers[:]
        logs.configure("off", self.path)
        get_logger("gamdl.test").error("event")
        logs.shutdown()
        self.assertFalse(self.path.exists())
        self.assertEqual(logging.getLogger("gamdl").handlers, before)

    def test_unhandled_error_is_logged_instead_of_dumped(self):
        config = self.root / "config.yml"
        with patch(
            "gamdl.cli.commands.runner.run_rip",
            side_effect=RuntimeError("boom token=S3CRET"),
        ):
            for level, traceback_shown in (("info", False), ("off", True)):
                with self.subTest(level):
                    result = CliRunner().invoke(
                        main,
                        ["--config", str(config), "--log-level", level]
                        + ["rip", "https://music.apple.com/us/song/a/1"],
                    )
                    self.assertEqual(result.exit_code, 1)
                    self.assertIn("RuntimeError: boom", result.output)
                    self.assertNotIn("S3CRET", result.output)
                    self.assertEqual("Traceback" in result.output, traceback_shown)
        self.assertIn("Traceback", self.path.read_text())


class ErrorMessageTests(unittest.TestCase):
    def test_file_errors_name_the_cause_and_file(self):
        for code, text in (
            (errno.ENOSPC, "disk is full"),
            (errno.EROFS, "read-only"),
            (errno.EACCES, "No permission"),
            (errno.ENOENT, "drive connected"),
            (errno.EIO, "stopped responding"),
        ):
            message, expected = short_error(OSError(code, "x", "/music/a.m4a"))
            with self.subTest(text):
                self.assertIn(text, message)
                self.assertIn("/music/a.m4a", message)
                self.assertTrue(expected)

    def test_only_temporary_failures_are_retried(self):
        saved = DownloadFinalizationError(Path("a.m4a"), "lyrics")
        saved.__cause__ = GamdlTransportError("down")
        for error in (
            GamdlTransportError("down"),
            GamdlRateLimitError(),
            GamdlApiResponseError("bad gateway", status_code=502),
            OSError("Streaming request failed after retries"),
            saved,
        ):
            self.assertTrue(is_transient(error), error)
        for error in (
            GamdlAuthenticationError("no"),
            GamdlApiResponseError("missing", status_code=404),
            OSError(errno.ENOSPC, "full"),
            ValueError("bug"),
        ):
            self.assertFalse(is_transient(error), error)


class RetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch("gamdl.cli.retry.asyncio.sleep", new=AsyncMock())
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)
        self.media = Mock(id="1")

    def result(self, status=MediaStatus.DOWNLOADED):
        return DownloadResult("1", Path("a.m4a"), status, 1, None)

    async def test_recovers_and_honors_the_servers_waiting_time(self):
        notes = []
        download = AsyncMock(
            side_effect=[
                GamdlRateLimitError(retry_after=30),
                GamdlRateLimitError(retry_after=9999),
                self.result(),
            ]
        )
        result = await download_with_retries(
            download, self.media, title="Song", on_retry=notes.append
        )
        self.assertEqual(result.status, MediaStatus.DOWNLOADED)
        self.assertEqual([c.args[0] for c in self.sleep.await_args_list], [30, 120])
        self.assertIn("Song: Apple Music rate limit reached", notes[0])

    async def test_gives_up_and_does_not_retry_permanent_errors(self):
        download = AsyncMock(side_effect=GamdlTransportError("down"))
        with self.assertRaises(GamdlTransportError):
            await download_with_retries(download, self.media, title="Song")
        self.assertEqual(download.await_count, 3)
        download = AsyncMock(side_effect=GamdlAuthenticationError("no"))
        with self.assertRaises(GamdlAuthenticationError):
            await download_with_retries(download, self.media, title="Song")
        self.assertEqual(download.await_count, 1)

    async def test_saved_song_is_not_downloaded_again(self):
        error = DownloadFinalizationError(Path("a.m4a"), "lyrics", self.result())
        error.__cause__ = GamdlTransportError("down")
        download = AsyncMock(side_effect=[error, self.result(MediaStatus.SKIPPED)])
        result = await download_with_retries(
            download, self.media, title="Song", overwrite=True
        )
        self.assertEqual(result.status, MediaStatus.DOWNLOADED)
        self.assertFalse(download.await_args.kwargs["overwrite"])

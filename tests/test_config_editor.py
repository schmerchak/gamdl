"""The settings editor: keyboard use, validation and careful saving."""

import asyncio
import unittest
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import click
import yaml
from click.testing import CliRunner
from prompt_toolkit.input import create_pipe_input

from gamdl.cli.config.editor import problem, read_settings, save_changes
from gamdl.cli.config.loader import ConfigError, load_config
from gamdl.cli.config.models import AppConfig
from gamdl.cli.config.schema import CHOICES, HELP, SECTIONS, settings
from gamdl.cli.main import main
from gamdl.cli.tui.config_editor import ConfigEditor
from tests.test_tui_menus import AlternateScreenOutput

DOWN, ENTER, BACK, CLEAR = "\x1b[B", "\r", "\x7f", "\x15"


class _Files(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name).resolve() / "config.yml"


class SchemaTests(unittest.TestCase):
    def test_every_setting_is_described(self):
        defaults = asdict(AppConfig())
        del defaults["config_version"]
        self.assertEqual(set(SECTIONS), set(defaults))
        names = {f"{s}.{key}" for s, values in defaults.items() for key in values}
        self.assertEqual(set(HELP), names)
        self.assertLessEqual(set(CHOICES), names)

    def test_offered_choices_are_valid(self):
        for section in SECTIONS:
            for item in settings(section):
                for choice in item.choices:
                    values = asdict(AppConfig())
                    is_list = isinstance(item.default, list)
                    values[section][item.key] = [choice] if is_list else choice
                    with self.subTest(item.name, choice=choice):
                        self.assertIsNone(problem(values))


class SaveTests(_Files):
    def test_comments_order_and_other_settings_survive(self):
        self.path.write_text(
            "# My settings\n"
            "download:   # speeds\n"
            "  max_height: 720  # small screen\n"
            "  song_codec_priority:\n"
            "  - aac  # default\n"
            "  # keep this note\n"
            "  overwrite: false\n"
            "output:\n"
            "  directory: '/music'\n"
        )
        save_changes(
            self.path,
            {
                ("download", "max_height"): 2160,
                ("download", "song_codec_priority"): ["alac", "aac"],
                ("download", "fail_fast"): True,
                ("library", "paths"): ["/Volumes/CDs: ripped", "~/Müsic"],
                ("output", "directory"): None,
            },
        )
        text = self.path.read_text()
        for kept in ("# My settings", "# speeds", "# small screen", "# keep this note"):
            self.assertIn(kept, text)
        values = read_settings(self.path)
        self.assertEqual(values["download"]["max_height"], 2160)
        self.assertEqual(values["download"]["song_codec_priority"], ["alac", "aac"])
        self.assertTrue(values["download"]["fail_fast"])
        self.assertFalse(values["download"]["overwrite"])
        self.assertEqual(
            values["library"]["paths"], ["/Volumes/CDs: ripped", "~/Müsic"]
        )
        self.assertIsNone(values["output"]["directory"])

    def test_every_default_value_can_be_written_in_place(self):
        self.path.write_text(yaml.safe_dump(asdict(AppConfig()), sort_keys=False))
        for section in SECTIONS:
            for item in settings(section):
                save_changes(self.path, {(section, item.key): item.default})
        self.assertEqual(read_settings(self.path), asdict(AppConfig()))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_unusual_layout_is_backed_up_before_rewriting(self):
        self.path.write_text("ui: {no_progress: true}  # mine\n")
        save_changes(self.path, {("ui", "max_visible_tracks"): 9})
        saved = load_config(self.path)
        self.assertEqual((saved.ui.no_progress, saved.ui.max_visible_tracks), (True, 9))
        backup = self.path.with_name("config.yml.bak1")
        self.assertIn("# mine", backup.read_text())

    def test_upgrade_adds_new_settings_and_keeps_comments(self):
        old = asdict(AppConfig())
        del old["library"], old["logging"], old["output"]["no_tag"]
        text = "# mine\n" + yaml.safe_dump(old, sort_keys=False)
        text = text.replace("max_height: 1080", "max_height: 720  # small screen")
        self.path.write_text(text)
        self.path.with_name("config.yml.bak").write_text("older backup")
        self.assertEqual(load_config(self.path).download.max_height, 720)
        upgraded = self.path.read_text()
        self.assertIn("# mine", upgraded)
        self.assertIn("# small screen", upgraded)
        self.assertLess(upgraded.index("  paths:"), upgraded.index("  download_owned:"))
        self.assertEqual(set(yaml.safe_load(upgraded)), set(asdict(AppConfig())))
        load_config(self.path)
        self.assertEqual(self.path.read_text(), upgraded)
        backup = self.path.with_name("config.yml.bak")
        self.assertEqual(backup.read_text(), "older backup")

    def test_symlinked_config_stays_a_symlink(self):
        real = self.path.with_name("dotfiles.yml")
        real.write_text("ui:\n  no_progress: false\n")
        self.path.symlink_to(real)
        save_changes(self.path, {("ui", "no_progress"): True})
        self.assertTrue(self.path.is_symlink())
        self.assertIn("true", real.read_text())

    def test_invalid_change_is_refused_without_writing(self):
        self.path.write_text("ui:\n  no_progress: false\n")
        with self.assertRaises(ConfigError):
            save_changes(self.path, {("download", "max_height"): 0})
        self.assertEqual(self.path.read_text(), "ui:\n  no_progress: false\n")


class EditorTests(_Files):
    def edit(self, *keys, during=None):
        async def session():
            output = AlternateScreenOutput()
            with create_pipe_input() as pipe:
                editor = ConfigEditor(self.path, input=pipe, output=output)
                task = asyncio.create_task(editor.run())
                await asyncio.wait_for(output.started.wait(), 3)
                for key in keys:
                    if callable(key):
                        key(editor)
                    else:
                        pipe.send_text(key)
                    await asyncio.sleep(0.04)
                return await asyncio.wait_for(task, 3)

        return asyncio.run(session())

    def open(self, section, key):
        names = [item.key for item in settings(section)]
        return DOWN * list(SECTIONS).index(section) + ENTER, (
            DOWN * names.index(key) + ENTER
        )

    # From a section page: back to the top, then to the Save row.
    @staticmethod
    def save(section):
        return BACK, DOWN * (len(SECTIONS) - list(SECTIONS).index(section)) + ENTER

    def test_toggle_text_and_choice_are_saved(self):
        saved = self.edit(*self.open("ui", "no_progress"), *self.save("ui"))
        self.assertEqual(saved, 1)
        self.assertTrue(load_config(self.path).ui.no_progress)
        self.edit(
            *self.open("download", "max_height"),
            CLEAR + "0" + ENTER,
            lambda e: self.assertIn("positive integer", e.ui.description),
            CLEAR + "2160" + ENTER,
            *self.save("download"),
        )
        self.assertEqual(load_config(self.path).download.max_height, 2160)
        self.edit(*self.open("search", "api"), DOWN + ENTER, *self.save("search"))
        self.assertEqual(load_config(self.path).search.api, "itunes")

    def test_folder_list_accepts_dragged_paths(self):
        folder = self.path.parent / "My CDs"
        folder.mkdir()
        dragged = str(folder).replace(" ", "\\ ")
        self.edit(
            *self.open("library", "paths"),
            ENTER,
            dragged + " " + ENTER,
            DOWN * 2 + ENTER,
            *self.save("library"),
        )
        self.assertEqual(load_config(self.path).library.paths, [str(folder)])

    def test_leaving_with_changes_asks_first(self):
        saved = self.edit(
            *self.open("ui", "no_progress"),
            BACK,
            BACK,
            lambda e: self.assertIn("1 unsaved change", e.ui.description),
            DOWN + ENTER,
        )
        self.assertEqual(saved, 0)
        self.assertFalse(self.path.exists())

    def test_changes_made_in_another_program_are_kept(self):
        self.path.write_text("ui:\n  no_progress: false\n")

        def outside(_editor):
            self.path.write_text("ui:\n  no_progress: false\nsearch:\n  api: itunes\n")

        self.edit(*self.open("ui", "no_progress"), outside, *self.save("ui"))
        config = load_config(self.path)
        self.assertEqual((config.ui.no_progress, config.search.api), (True, "itunes"))

    def test_invalid_value_is_shown_and_can_be_repaired(self):
        self.path.write_text("download:\n  max_height: tall\n")
        self.edit(
            lambda e: self.assertIn("Needs fixing", e.ui.description),
            *self.open("download", "max_height"),
            CLEAR + "1080" + ENTER,
            *self.save("download"),
        )
        self.assertEqual(load_config(self.path).download.max_height, 1080)

    def test_control_c_saves_nothing(self):
        with self.assertRaises(click.Abort):
            self.edit(*self.open("ui", "no_progress"), "\x03")
        self.assertFalse(self.path.exists())


class EditCommandTests(_Files):
    def invoke(self, *args, input=None):
        with (
            patch("gamdl.cli.prompts.interactive", return_value=True),
            patch(
                "gamdl.cli.tui.config_editor.ConfigEditor.run",
                new=lambda self: asyncio.sleep(0, 0),
            ),
        ):
            return CliRunner().invoke(
                main, ["--config", str(self.path), *args], input=input
            )

    def test_broken_yaml_is_backed_up_only_after_confirmation(self):
        self.path.write_text("output:\n  directory: [\n")
        result = self.invoke("config", "edit", input="n\n")
        self.assertIn("not valid YAML at line", result.output)
        self.assertIn("[", self.path.read_text())
        result = self.invoke("config", "edit", input="y\n")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("[", self.path.with_name("config.yml.bak1").read_text())

    def test_other_commands_point_to_the_editor(self):
        self.path.write_text("download:\n  max_height: tall\n")
        for command in (["database", "info"], ["config", "show"]):
            with self.subTest(command):
                result = self.invoke(*command)
                self.assertEqual(result.exit_code, 1)
                self.assertIn("gamdl config edit", result.output)
        self.assertEqual(self.invoke("config", "path").exit_code, 0)

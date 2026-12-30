"""Fish completions, checked by fish itself where it is installed."""

import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import click
from click.testing import CliRunner

from gamdl.cli.completions import COMMA_LISTS, FILES, FOLDERS, fish_script
from gamdl.cli.main import main


class CompletionTests(unittest.TestCase):
    def test_special_options_still_exist(self):
        def options(command):
            yield from (p.name for p in command.params)
            for child in getattr(command, "commands", {}).values():
                yield from options(child)

        self.assertLessEqual({*COMMA_LISTS, *FILES, *FOLDERS}, set(options(main)))

    def test_output_is_only_the_script_even_with_a_broken_config(self):
        with TemporaryDirectory() as temporary:
            config = Path(temporary) / "config.yml"
            config.write_text("output: [")
            environment = {**os.environ, "GAMDL_CONFIG": str(config)}
            result = subprocess.run(
                [sys.executable, "-c"]
                + ["from gamdl.cli.main import main; main()", "completions", "fish"],
                capture_output=True,
                text=True,
                env=environment,
            )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout, fish_script(main))

    def test_install_keeps_an_existing_file_and_can_be_repeated(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary) / "fish" / "completions"
            folder.mkdir(parents=True)
            target = folder / "gamdl.fish"
            target.write_text("# mine\n")
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": temporary}):
                for _ in range(2):
                    result = CliRunner().invoke(
                        main, ["completions", "fish", "--install"]
                    )
                    self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("gamdl completions fish", target.read_text())
            self.assertEqual((folder / "gamdl.fish.bak").read_text(), "# mine\n")
            self.assertEqual(len(list(folder.iterdir())), 2)

    @unittest.skipUnless(shutil.which("fish"), "fish is not installed")
    def test_fish_completes_commands_options_and_values(self):
        with TemporaryDirectory() as temporary:
            script = Path(temporary) / "gamdl.fish"
            script.write_text(fish_script(main))
            (Path(temporary) / "folder").mkdir()
            (Path(temporary) / "urls.txt").touch()

            def complete(line):
                result = subprocess.run(
                    ["fish", "--no-config", "-c"]
                    + ["source $argv[1]; complete -C $argv[2]", str(script), line],
                    capture_output=True,
                    text=True,
                    cwd=temporary,
                )
                self.assertEqual(result.stderr, "")
                return {row.split("\t")[0] for row in result.stdout.splitlines()}

            self.assertLessEqual({"rip", "dedupe", "config"}, complete("gamdl "))
            self.assertEqual(complete("gamdl database "), {"info", "scan", "prune"})
            self.assertIn("edit", complete("gamdl --config rip config "))
            self.assertIn("--dry-run", complete("gamdl database scan --d"))
            self.assertNotIn("--song-codec", complete("gamdl database scan --"))
            self.assertIn("alac", complete("gamdl rip --song-codec "))
            self.assertIn("--song-codec=alac", complete("gamdl rip --song-codec="))
            items = complete("gamdl rip --exclude-tags title,")
            self.assertIn("title,lyrics", items)
            self.assertNotIn("title,title", items)
            self.assertIn("urls.txt", complete("gamdl rip "))
            self.assertEqual(complete("gamdl rip --output-dir "), {"folder/"})
            self.assertEqual(complete("gamdl search song --max-height "), set())

    def test_every_option_is_listed(self):
        script = fish_script(main)
        for command in (main, *main.commands.values()):
            for param in command.params:
                if isinstance(param, click.Option):
                    for name in (*param.opts, *param.secondary_opts):
                        if name.startswith("--"):
                            self.assertIn(f" -l {name[2:]}", script)

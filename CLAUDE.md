# Working on this fork

This fork is the user's everyday `gamdl`, not only a development copy.

## When you finish making changes, install them

After the last change of a task, without being asked:

1. Run the tests and `uvx ruff format --check .`. Do not install if they fail; say so instead.

   ```bash
   uv sync --locked --all-extras
   uv run --no-sync python -m unittest discover -s tests
   ```

   On macOS, set `TMPDIR` to a path without symlinks (not `/var/...`), or a few tests
   fail on path spelling. Set `HOME` to a temporary folder so tests cannot touch `~/.gamdl`.
2. Build and install:

   ```bash
   uv tool install --python 3.13 --reinstall-package gamdl --force ".[widevine,playready]"
   ```

3. Check the installed command from outside the repository: `~/.local/bin/gamdl --version`,
   plus the command that changed. Use `--config` with a temporary file for anything that
   loads settings, because loading can update the real `~/.gamdl/config.yml`.

Building needs Rust (`brew install rust`) and the submodules
(`git submodule update --init --recursive`).

Installing is not permission to commit or push; ask for those.

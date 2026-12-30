"""Print or install shell completions."""

import os
from pathlib import Path

import click

from ..completions import fish_script

_MARKER = "# Installed by `gamdl completions fish --install`"
_LOADER = f"{_MARKER}\ngamdl completions fish 2>/dev/null | source\n"


@click.group("completions")
def completions_group() -> None:
    """Set up command completion for your shell."""


@completions_group.command("fish")
@click.option(
    "--install",
    is_flag=True,
    help="Enable completions in every new fish session",
)
@click.pass_context
def fish(ctx: click.Context, install: bool) -> None:
    """Print fish completions, or install them with --install."""
    if not install:
        click.echo(fish_script(ctx.find_root().command), nl=False)
        return
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    path = config / "fish" / "completions" / "gamdl.fish"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and _MARKER not in path.read_text(errors="replace"):
            backup = path.with_name("gamdl.fish.bak")
            number = 1
            while backup.exists():
                number += 1
                backup = path.with_name(f"gamdl.fish.bak{number}")
            path.rename(backup)
            click.echo(f"Saved your existing completions as {backup}")
        path.write_text(_LOADER)
    except OSError as error:
        raise click.ClickException(f"Cannot write {path}: {error.strerror}") from None
    click.echo(f"Installed {path}. Completions work in new fish sessions.")

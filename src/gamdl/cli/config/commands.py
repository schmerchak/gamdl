"""Explicit config lifecycle commands; ordinary downloads are read-only."""

import asyncio
from dataclasses import asdict
from pathlib import Path

import click
import yaml

from gamdl import __version__

from .loader import ConfigError, load_config
from .models import AppConfig


@click.group(name="config")
def config_group() -> None:
    """Edit, initialize, inspect or validate Gamdl YAML settings."""


@config_group.command("path")
@click.pass_context
def show_path(ctx: click.Context) -> None:
    """Print the effective YAML configuration path."""
    click.echo(ctx.find_root().obj["config_path"])


@config_group.command("init")
@click.option("--force", is_flag=True, help="Replace an existing YAML config")
@click.pass_context
def initialize(ctx: click.Context, force: bool) -> None:
    """Write a commented, versioned YAML config explicitly."""
    path: Path = ctx.find_root().obj["config_path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    template = (
        f"# Gamdl {__version__} configuration; CLI flags override these values.\n"
        "# Configuration schema changes are normalized automatically.\n"
        "\n" + yaml.safe_dump(asdict(AppConfig()), sort_keys=False, allow_unicode=True)
    )
    try:
        # Exclusive creation by default; --force intentionally opts into replace.
        with path.open("w" if force else "x", encoding="utf-8") as output:
            output.write(template)
    except FileExistsError:
        raise click.ClickException(
            f"Config already exists: {path} (use --force)"
        ) from None
    except OSError:
        raise click.ClickException("Unable to write config") from None
    click.echo(f"Created config at {path.absolute()}")


@config_group.command("edit")
@click.pass_context
def edit(ctx: click.Context) -> None:
    """Change settings in a full-screen editor."""
    from ..prompts import require_terminal
    from ..tui.config_editor import ConfigEditor
    from .editor import back_up

    root = ctx.find_root().obj
    path: Path = root["config_path"]
    if root["no_config"]:
        raise click.UsageError("'config edit' cannot be combined with --no-config")
    require_terminal("The settings editor")
    try:
        editor = ConfigEditor(path)
    except ConfigError as error:
        click.echo(f"{error}: {path}", err=True)
        click.confirm("Back it up and start from the default settings?", abort=True)
        try:
            click.echo(f"Saved the old file as {back_up(path)}")
            path.write_text("", encoding="utf-8")
            editor = ConfigEditor(path)
        except (OSError, ConfigError) as failure:
            raise click.ClickException(f"Cannot replace {path}: {failure}") from None
    count = asyncio.run(editor.run())
    click.echo(
        f"Saved {count} setting{'' if count == 1 else 's'} to {path}"
        if count
        else "No settings changed."
    )


def _load(path: Path | None):
    try:
        return load_config(path)
    except ConfigError as error:
        raise click.ClickException(
            f"{error}\nRun 'gamdl config edit' to fix {path}"
        ) from None


@config_group.command("validate")
@click.pass_context
def validate(ctx: click.Context) -> None:
    """Validate YAML options without modifying the file."""
    root = ctx.find_root().obj
    if (
        root["config_explicit"]
        and not root["no_config"]
        and not root["config_path"].is_file()
    ):
        raise click.ClickException("Specified YAML configuration does not exist")
    config = _load(None if root["no_config"] else root["config_path"])
    if not root["no_config"] and not root["config_path"].is_file():
        click.echo(
            "No YAML config found; built-in defaults are valid (use 'gamdl config init')."
        )
    else:
        click.echo(
            f"Valid config_version={config.config_version}: {root['config_path']}"
        )


@config_group.command("show")
@click.pass_context
def show(ctx: click.Context) -> None:
    """Show the effective YAML config (never includes authentication tokens)."""
    root = ctx.find_root().obj
    config = _load(None if root["no_config"] else root["config_path"])
    shown = asdict(config)
    click.echo(yaml.safe_dump(shown, sort_keys=False, allow_unicode=True))

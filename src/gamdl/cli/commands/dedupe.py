"""Review duplicate songs and move the rejected copies to the Trash."""

from __future__ import annotations

import asyncio
from pathlib import Path

import click
from rich.text import Text

from gamdl.dedupe import Decision, remove_duplicates
from gamdl.download.database import MediaDatabase
from gamdl.local_library import LocalLibrary, LocalTrack

from ..local_library import cache_path, scan_library
from ..output import console, info, success, warning
from ..prompts import interactive


def _size(count: int) -> str:
    value = float(count)
    for unit in ("bytes", "KB", "MB"):
        if value < 1000:
            return f"{value:.0f} {unit}"
        value /= 1000
    return f"{value:.1f} GB"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _describe(group: list[LocalTrack], number: int, total: int) -> Text:
    track = group[0].info
    text = Text(f"{number}/{total}  ", style="dim")
    text.append(f"{track.artist or track.album_artist or 'Unknown'} – {track.title}")
    text.append(f"  ({track.album})", style="dim")
    for i, copy in enumerate(group, 1):
        keep = i == 1
        text.append(
            f"\n  {i}. {'keep ' if keep else 'trash'}  ",
            style="green" if keep else "yellow",
        )
        text.append(f"{copy.quality}, {_size(copy.size)}  {copy.path}")
    return text


def _review(groups: list[list[LocalTrack]]) -> list[Decision]:
    """Let the user pick another keeper, or leave a group alone."""
    decisions = []
    output = console()
    for number, group in enumerate(groups, 1):
        output.print(_describe(group, number, len(groups)), soft_wrap=True)
        answer = click.prompt(
            "Keep which copy? (a number, or s to leave this group alone)",
            type=click.Choice([*(str(i + 1) for i in range(len(group))), "s"]),
            default="1",
            show_choices=False,
        )
        if answer != "s":
            keep = group[int(answer) - 1]
            decisions.append(Decision(keep, tuple(t for t in group if t is not keep)))
    return decisions


@click.command("dedupe")
@click.option(
    "--directory",
    "directories",
    multiple=True,
    type=click.Path(path_type=Path, file_okay=False),
    help="Folder to check (repeatable; default: output.directory and library.paths)",
)
@click.option("--dry-run", is_flag=True, help="List duplicates without asking")
@click.option("--yes", is_flag=True, help="Trash the suggested copies without asking")
@click.pass_context
def dedupe(
    ctx: click.Context, directories: tuple[Path, ...], dry_run: bool, yes: bool
) -> None:
    """Find songs you have more than once and move extra copies to the Trash.

    Only copies from the same album count, so a song on both an album and a
    compilation is left alone. Nothing is ever deleted permanently.
    """
    settings = ctx.find_root().obj["settings"]
    folders = list(directories)
    if not folders:
        directory = settings.output.directory
        if directory is None and not settings.library.paths:
            from ..output_setup import resolve_output_directory

            directory = asyncio.run(resolve_output_directory(None))
        folders = [Path(p) for p in (directory, *settings.library.paths) if p]
    library = LocalLibrary(folders, cache_path=cache_path(settings.database.path))
    report = scan_library(library, console(stderr=True))
    if len(report.unavailable) == len(library.folders) and not report.files:
        raise click.ClickException("None of the music folders are available")
    groups = library.duplicate_groups()
    output = console()
    if not groups:
        success(f"No duplicates among {report.files} audio files.")
        return
    for number, group in enumerate(groups, 1):
        output.print(_describe(group, number, len(groups)), soft_wrap=True)
    extras = [track for group in groups for track in group[1:]]
    output.print(
        f"\n[bold]{len(extras)} extra "
        f"{'copy' if len(extras) == 1 else 'copies'}[/bold] in {len(groups)} "
        f"{'group' if len(groups) == 1 else 'groups'}, "
        f"{_size(sum(track.size for track in extras))}."
    )
    if any(
        "Media.localized" in t.path.parts or "iTunes" in t.path.parts for t in extras
    ):
        warning(
            "Some extras are managed by the Music app, which will show them as "
            "missing once they are in the Trash."
        )
    if dry_run:
        return
    decisions = [Decision(group[0], tuple(group[1:])) for group in groups]
    if not yes:
        if not interactive():
            info("Nothing was moved. Add --yes to move the extras to the Trash.")
            return
        answer = click.prompt(
            "Move the extras to the Trash? (y = yes, r = review each group, n = no)",
            type=click.Choice(["y", "r", "n"]),
            default="n",
            show_choices=False,
        )
        if answer == "n":
            info("Nothing was moved.")
            return
        if answer == "r":
            decisions = _review(groups)
    if not decisions:
        info("Nothing was moved.")
        return
    database = None
    if settings.output.directory is not None:
        database = MediaDatabase(
            Path(settings.database.path).expanduser(), root=settings.output.directory
        )
    result = remove_duplicates(decisions, folders=library.folders, database=database)
    for problem in result.problems:
        warning(problem)
    success(
        f"Moved {_count(len(result.trashed), 'file')} to the Trash "
        f"({_size(result.bytes_freed)}); "
        f"updated {_count(result.playlists_updated, 'playlist')}."
    )
    if result.problems:
        raise SystemExit(1)

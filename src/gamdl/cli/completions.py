"""Generate fish completions from the Click command tree.

Fish evaluates the script once per session, so pressing Tab never has to start
Python, and the options always match the installed version.
"""

from __future__ import annotations

import click

from gamdl.media import MusicVideoCodec, SongCodec
from gamdl.media.constants import ARTIST_AUTO_SELECT_NAMES, LIBRARY_AUTO_SELECT_NAMES

from .config.schema import HELP
from .options import TAG_NAMES

_SETTING_HELP = {name.partition(".")[2]: text for name, text in HELP.items()}

# Options whose text type hides what they accept.
COMMA_LISTS: dict[str, tuple[str, ...]] = {
    "song_codec_priority": tuple(c.value for c in SongCodec),
    "music_video_codec_priority": tuple(c.value for c in MusicVideoCodec),
    "exclude_tags": TAG_NAMES,
    "artist_auto_select": (*ARTIST_AUTO_SELECT_NAMES, "all"),
    "library_auto_select": (*LIBRARY_AUTO_SELECT_NAMES, "all"),
}
FOLDERS = frozenset({"output_dir", "temp_path", "library_path"})
FILES = frozenset({"database_path", "widevine_device_path", "playready_device_path"})

_HELPERS = """\
function __gamdl_at --description 'Test which gamdl subcommand is being typed'
    set -l path
    set -l skip 0
    for word in (commandline -opc)[2..]
        if test $skip = 1
            set skip 0
        else if contains -- $word {root_values}
            set skip 1
        else if contains -- (string join -- ' ' $path $word) {paths}
            set path $path $word
        end
    end
    set -l typed (string join -- ' ' $path)
    test "$typed" = "$argv[1]"
end

function __gamdl_list --description 'Complete one item of a comma-separated list'
    set -l typed (string replace -r '^--[^=]*=' '' -- (commandline -ct))
    set -l prefix (string match -r '^.*,' -- $typed)
    set -l used (string split , -- $typed)
    for item in $argv
        contains -- $item $used; or echo $prefix$item
    end
end
"""


def _quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _arguments(option: click.Option) -> str:
    """Describe an option's value to fish."""
    if option.is_flag or option.count:
        return ""
    if option.name in COMMA_LISTS:
        return " -xa " + _quote(f"(__gamdl_list {' '.join(COMMA_LISTS[option.name])})")
    if isinstance(option.type, click.Choice):
        return " -xa " + _quote(" ".join(map(str, option.type.choices)))
    folder = isinstance(option.type, click.Path) and not option.type.file_okay
    if folder or option.name in FOLDERS:
        return " -xa '(__fish_complete_directories)'"
    if isinstance(option.type, click.Path) or option.name in FILES:
        return " -rF"
    return " -x"


def _walk(command: click.Command, path: tuple[str, ...] = ()):
    yield path, command
    if isinstance(command, click.Group):
        for name, child in command.commands.items():
            if not child.hidden:
                yield from _walk(child, (*path, name))


def fish_script(root: click.Group) -> str:
    """Return a complete fish completion script for ``gamdl``."""
    commands = list(_walk(root))
    root_values = [
        name
        for option in root.params
        if isinstance(option, click.Option) and not option.is_flag
        for name in option.opts
    ]
    paths = [_quote(" ".join(path)) for path, _ in commands if path]
    lines = [
        _HELPERS.replace("{root_values}", " ".join(root_values)).replace(
            "{paths}", " ".join(paths)
        ),
        "complete -c gamdl -f",
    ]
    for path, command in commands:
        at = f"complete -c gamdl -n {_quote('__gamdl_at ' + _quote(' '.join(path)))}"
        if isinstance(command, click.Group):
            lines.extend(
                f"{at} -a {name} -d {_quote(child.get_short_help_str(70))}"
                for name, child in command.commands.items()
                if not child.hidden
            )
        for option in command.get_params(click.Context(command)):
            if not isinstance(option, click.Option) or option.hidden:
                # `rip` reads URL lists from files; other arguments are text.
                if path == ("rip",):
                    lines.append(f"{at} -F")
                continue
            text = option.help or _SETTING_HELP.get(option.name or "")
            description = f" -d {_quote(text)}" if text else ""
            for name in (*option.opts, *option.secondary_opts):
                flag = f"-l {name[2:]}" if name.startswith("--") else f"-s {name[1:]}"
                lines.append(f"{at} {flag}{_arguments(option)}{description}")
    return "\n".join(lines) + "\n"

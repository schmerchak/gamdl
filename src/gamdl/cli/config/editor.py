"""Write individual settings into the YAML file, leaving the rest as it is."""

from __future__ import annotations

import copy
import os
import re
import shutil
from dataclasses import asdict
from pathlib import Path
from typing import Any

import yaml

from .loader import (
    ConfigError,
    _merge,
    _migrate_legacy_auth,
    _migrate_legacy_concurrency,
    _persist,
    _UniqueLoader,
    _validate,
)
from .models import AppConfig

Changes = dict[tuple[str, str], Any]


def _parse(text: str) -> dict[str, Any]:
    try:
        loaded = yaml.load(text, Loader=_UniqueLoader)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark is not None else ""
        raise ConfigError(f"The config file is not valid YAML{where}") from error
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ConfigError("The config file must contain named settings")
    return _migrate_legacy_auth(_migrate_legacy_concurrency(loaded))


def read_settings(path: Path) -> dict[str, Any]:
    """Read every setting, including invalid values so they can be corrected."""
    values = asdict(AppConfig())
    if path.is_file():
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise ConfigError(f"Cannot read config: {error}") from error
        _merge(values, _parse(text))
    return values


def problem(values: dict[str, Any]) -> tuple[str | None, str] | None:
    """Return the first invalid setting's dotted name (if known) and message."""
    try:
        _validate(copy.deepcopy(values))
    except (ConfigError, TypeError, ValueError) as error:
        match = re.search(r"\b([a-z]+\.[a-z_]+)\b", str(error))
        return (match.group(1) if match else None), str(error)
    return None


def _splice(text: str, name: tuple[str, str], value: Any) -> str:
    """Replace one ``section: {key: value}`` in place, or add it."""
    section, key = name
    rendered = yaml.safe_dump(
        value, default_flow_style=True, allow_unicode=True, width=10**9
    )
    rendered = rendered.removesuffix("\n").removesuffix("\n...")
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    entries = root.value if isinstance(root, yaml.MappingNode) else []
    body = next((node for k, node in entries if k.value == section), None)
    if body is None:
        gap = "" if not text or text.endswith("\n") else "\n"
        return f"{text}{gap}{section}:\n  {key}: {rendered}\n"
    if not isinstance(body, yaml.MappingNode) or body.flow_style or not body.value:
        raise ConfigError(f"Cannot edit {section} in place")
    for key_node, node in body.value:
        if key_node.value == key:
            start = text.index(":", key_node.end_mark.index) + 1
            end = node
            # A block list's own end mark includes any comments that follow it.
            while isinstance(end, yaml.CollectionNode) and not end.flow_style:
                end = end.value[-1]
            stop = max(start, end.end_mark.index)
            return f"{text[:start]} {rendered}{text[stop:]}"
    first = body.value[0][0].start_mark
    indent = " " * first.column
    return f"{text[: first.index]}{key}: {rendered}\n{indent}{text[first.index :]}"


def save_changes(path: Path, changes: Changes) -> None:
    """Apply ``changes`` to the file's current contents.

    The file is read again here, so edits made in another program while the
    editor was open are kept. Comments and formatting are kept too, except in a
    layout that cannot be edited in place; that file is backed up first.
    """
    text = ""
    if path.is_file():
        text = path.read_text(encoding="utf-8")
    expected = asdict(AppConfig())
    _merge(expected, _parse(text))
    for (section, key), value in changes.items():
        expected[section][key] = value
    if issue := problem(expected):
        raise ConfigError(issue[1])
    try:
        updated = text
        for name, value in changes.items():
            updated = _splice(updated, name, value)
        actual = asdict(AppConfig())
        _merge(actual, _parse(updated))
        in_place = actual == expected
    except (ConfigError, yaml.YAMLError, ValueError, IndexError, AttributeError):
        in_place = False
    if not in_place:
        if path.is_file():
            back_up(path)
        _persist(path, expected)
        return
    # Follow a symlinked config (common in dotfile setups) instead of replacing it.
    target = path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        with os.fdopen(
            os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600),
            "w",
            encoding="utf-8",
        ) as stream:
            stream.write(updated)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def back_up(path: Path) -> Path:
    """Copy the config to a new, never-overwritten backup name."""
    number = 1
    while (backup := path.with_name(f"{path.name}.bak{number}")).exists():
        number += 1
    shutil.copy2(path, backup)
    backup.chmod(0o600)
    return backup

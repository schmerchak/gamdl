"""Full-screen editor for the YAML configuration."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from ..config.editor import Changes, problem, read_settings, save_changes
from ..config.loader import ConfigError
from ..config.schema import SECTIONS, Setting, settings
from .components import MenuChoice
from .wizard import FullScreenWizard, WizardBack

_SAVE, _DISCARD = -1, -2


def display(value: Any) -> str:
    if value is None:
        return "not set"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(map(str, value)) or "none"
    return str(value)


class ConfigEditor:
    def __init__(self, path: Path, *, input: Any = None, output: Any = None) -> None:
        self.path = path
        self.original = read_settings(path)
        self.values = copy.deepcopy(self.original)
        self.ui = FullScreenWizard(
            summary=f"Editing {path}", input=input, output=output
        )

    @property
    def changes(self) -> Changes:
        return {
            (section, key): value
            for section in SECTIONS
            for key, value in self.values[section].items()
            if value != self.original[section][key]
        }

    async def run(self) -> int:
        """Return how many settings were saved."""
        return await self.ui.run(self._main)

    async def _main(self, ui: FullScreenWizard) -> int:
        cursor = 0
        message = ""
        sections = list(SECTIONS)
        while True:
            count = len(self.changes)
            issue = problem(self.values)
            if not message and issue:
                message = f"Needs fixing: {issue[1]}"
            menu = [
                MenuChoice(
                    SECTIONS[section],
                    i,
                    "needs fixing"
                    if issue and (issue[0] or "").startswith(section + ".")
                    else "",
                )
                for i, section in enumerate(sections)
            ]
            plural = "" if count == 1 else "s"
            menu.append(
                MenuChoice(
                    f"Save {count} change{plural} and close" if count else "Close",
                    _SAVE,
                )
            )
            if count:
                menu.append(MenuChoice("Close without saving", _DISCARD))
            try:
                chosen = await ui.choose(
                    "Settings", menu, description=message, cursor=cursor
                )
            except WizardBack:
                # Leaving with unsaved edits needs an explicit choice.
                if not count:
                    return 0
                message = f"You have {count} unsaved change{plural}"
                cursor = len(sections)
                continue
            message = ""
            if chosen == _DISCARD:
                return 0
            if chosen == _SAVE:
                if not count:
                    return 0
                try:
                    save_changes(self.path, self.changes)
                except (ConfigError, OSError, UnicodeError) as error:
                    message = f"Not saved: {error}"
                    cursor = len(sections)
                    continue
                return count
            cursor = chosen
            await self._section(sections[chosen])

    async def _section(self, section: str) -> None:
        cursor = 0
        while True:
            items = settings(section)
            issue = problem(self.values)
            menu = [
                MenuChoice(
                    f"{item.title:<28}",
                    i,
                    display(self.values[section][item.key])
                    + (" (changed)" if (section, item.key) in self.changes else "")
                    + (" (needs fixing)" if issue and issue[0] == item.name else ""),
                    item.help,
                )
                for i, item in enumerate(items)
            ]
            try:
                cursor = await self.ui.choose(SECTIONS[section], menu, cursor=cursor)
            except WizardBack:
                return
            await self._edit(items[cursor])

    async def _edit(self, item: Setting) -> None:
        current = self.values[item.section][item.key]
        try:
            if isinstance(item.default, bool):
                value = not current if isinstance(current, bool) else item.default
            elif isinstance(item.default, list):
                value = await self._list(item, current)
            elif item.choices:
                value = await self._choice(item, current)
            else:
                value = await self._text(item, current)
        except WizardBack:
            return
        self.values[item.section][item.key] = value

    def _error(self, item: Setting, value: Any) -> str | None:
        """Validate one setting alone, so another invalid one cannot block it."""
        from dataclasses import asdict

        from ..config.models import AppConfig

        candidate = asdict(AppConfig())
        candidate[item.section][item.key] = value
        issue = problem(candidate)
        return issue[1] if issue else None

    async def _choice(self, item: Setting, current: Any) -> Any:
        options: list[Any] = list(item.choices)
        if item.default is None:
            options.insert(0, None)
        index = await self.ui.choose(
            item.title,
            [
                MenuChoice(
                    display(option), i, "default" if option == item.default else ""
                )
                for i, option in enumerate(options)
            ],
            description=item.help,
            cursor=options.index(current) if current in options else 0,
        )
        return options[index]

    async def _text(self, item: Setting, current: Any) -> Any:
        text = "" if current is None else str(current)
        description = item.help
        while True:
            text = await self.ui.ask(
                item.title,
                f"Default: {display(item.default)}",
                description=description,
                default=text,
            )
            value = item.parse(text) if text.strip() else item.default
            if (error := self._error(item, value)) is None:
                return value
            description = error

    async def _list(self, item: Setting, current: Any) -> list[str]:
        """Pick known values in order, or manage free entries such as folders."""
        selected = list(current) if isinstance(current, list) else list(item.default)
        cursor = 0
        message = item.help
        while True:
            known = [*selected, *(c for c in item.choices if c not in selected)]
            menu = [
                MenuChoice(
                    f"{i + 1:>2}. {value}" if i < len(selected) else f"    {value}",
                    i,
                    hint="Enter removes it"
                    if i < len(selected)
                    else "Enter adds it at the end",
                )
                for i, value in enumerate(known)
            ]
            add, done = len(known), len(known) + 1
            if not item.choices:
                menu.append(MenuChoice("Add a folder", add))
            menu.append(MenuChoice("Done", done))
            chosen = await self.ui.choose(
                item.title, menu, description=message, cursor=min(cursor, len(menu) - 1)
            )
            cursor = chosen
            message = item.help
            if chosen == done:
                if (error := self._error(item, selected)) is None:
                    return selected
                message = error
            elif chosen == add:
                try:
                    text = await self.ui.ask(
                        item.title,
                        "Folder (you can drag it here)",
                        description=item.help,
                    )
                except WizardBack:
                    continue
                # Terminals quote dragged paths or escape their spaces.
                folder = text.strip().strip("'\"").replace("\\ ", " ")
                if not folder:
                    continue
                if folder not in selected:
                    selected.append(folder)
                if not Path(folder).expanduser().is_dir():
                    message = f"Added, but {folder} is not available right now"
            elif chosen < len(selected):
                del selected[chosen]
            else:
                selected.append(known[chosen])

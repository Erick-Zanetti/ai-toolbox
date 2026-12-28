"""What the Settings window holds while it is open. No GTK here.

Its pages edit these dicts in place. Saving writes only what they changed, so that an edit
made to the files by hand in the meantime stays."""

from __future__ import annotations

import copy

from .config import ConfigError
from .store import Store, merge


class Drafts:
    def __init__(self, store: Store):
        self.store = store
        self.data, self.commands, self.context = store.config(), store.commands(), store.context()
        self.pending: set[str] = set()  # "config", "context", "cmd:<id>"
        self.settle()

    def settle(self) -> None:
        """Take what is here as unchanged: the pages add the empty tables they need."""
        self._data, self._commands = copy.deepcopy(self.data), copy.deepcopy(self.commands)

    def current(self) -> tuple[dict, dict[str, dict]]:
        """config.toml and the commands as saving would leave them now, so that nobody agrees
        with a provider that a hand edit has replaced."""
        try:
            data, there = merge(self._data, self.data, self.store.config()), self.store.commands()
        except (ConfigError, OSError):
            return self.data, self.commands
        return data, {command_id: merge(self._commands.get(command_id, {}), command,
                                        there.get(command_id, command))
                      for command_id, command in self.commands.items()}

    def changed(self, what: str) -> None:
        self.pending.add(what)

    def save(self) -> str:
        """Why something could not be saved, "" when all was. What another try may save
        stays pending."""
        pending, self.pending = self.pending, set()
        reason = ""
        for what in pending:
            try:
                reason = self._save(what) or reason
            except (ConfigError, OSError, ValueError) as err:
                self.pending.add(what)
                reason = str(err)
        return reason

    def _save(self, what: str) -> str:
        if what == "config":
            reason = self.store.save_config(self.data, self._data)
            self._data = copy.deepcopy(self.data)
            return reason
        elif what == "context":
            self.store.save_context(self.context)
        elif (command_id := what.removeprefix("cmd:")) in self.commands:
            command = self.commands[command_id]
            self.store.save_command(command_id, command, self._commands.get(command_id))
            self._commands[command_id] = copy.deepcopy(command)
        return ""

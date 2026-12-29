"""Read and write the config files as plain dicts (what the settings window edits)."""

from __future__ import annotations

import copy
import datetime
import json
import re
from pathlib import Path

from . import config, files
from .config import CONFIG_DIR, ConfigError, ensure_user_config
from .i18n import t


# ── Minimal TOML writer for this config's shape ───────────────────────────

# Inside ''' ''' TOML turns \r\n into \n and takes no other control character but the tab.
_NOT_LITERAL = re.compile(r"'''|'\Z|[\x00-\x08\x0b-\x1f\x7f]")


def _quoted(text: str) -> str:
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def _scalar(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        if "\n" in value and not _NOT_LITERAL.search(value):
            return "'''\n" + value + "'''"  # exact round trip
        return _quoted(value)
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_scalar(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_key(k)} = {_scalar(v)}" for k, v in value.items()) + " }"
    raise TypeError(f"cannot write {type(value).__name__} to TOML")


def _key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else _quoted(key)


def _is_table_of_tables(value) -> bool:
    return isinstance(value, dict) and bool(value) and all(isinstance(v, dict) for v in value.values())


def _is_list_of_tables(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, dict) for v in value)


def _table(table: dict, name: str = "") -> list[str]:
    """Its lines: the values, then a [[name.key]] block for each table of a list."""
    blocks = {key: value for key, value in table.items() if _is_list_of_tables(value)}
    lines = [f"{_key(k)} = {_scalar(v)}" for k, v in table.items() if k not in blocks]
    for key, items in blocks.items():
        for item in items:
            lines += ["", f"[[{name}{_key(key)}]]", *(f"{_key(k)} = {_scalar(v)}" for k, v in item.items())]
    return lines


def dumps(data: dict, header: str = "") -> str:
    """Scalars first; a dict of dicts becomes [a.b] tables, any other dict
    becomes [a] with nested dicts written inline; a list of dicts, [[a.b]] tables."""
    lines = [header.rstrip()] if header else []
    lines += _table({key: value for key, value in data.items() if not isinstance(value, dict)})
    for key, value in data.items():
        if not isinstance(value, dict):
            continue
        sections = value.items() if _is_table_of_tables(value) else [(None, value)]
        for sub, table in sections:
            name = _key(key) if sub is None else f"{_key(key)}.{_key(sub)}"
            lines += ["", f"[{name}]", *_table(table, f"{name}.")]
    return "\n".join(lines).lstrip("\n") + "\n"


# ── Edits from two sides ──────────────────────────────────────────────────

_ABSENT = object()
_POSITIONAL = ("pair",)  # lists whose places have a meaning: one value, not a set of items
_ORDERED = ("apps",)  # lists whose order decides something: two edits have no safe sum


def _merge_items(base: list, mine: list, theirs: list) -> list:
    """In my order: what neither side removed and what I added, then what they added."""
    return [*(x for x in mine if x in theirs or x not in base),
            *(x for x in theirs if x not in base and x not in mine)]


def merge(base: dict, mine: dict, theirs: dict) -> dict:
    """`theirs` with the changes that lead from `base` to `mine`, key by key. When both
    changed the app rules theirs stay: an order nobody chose could send text elsewhere."""
    merged = {}
    for key in dict.fromkeys([*theirs, *mine]):
        old, new, now = (side.get(key, _ABSENT) for side in (base, mine, theirs))
        if new == old or (key in _ORDERED and now not in (old, new)):
            value = now
        elif isinstance(new, dict) and (now is _ABSENT or isinstance(now, dict)):
            value = merge(old if isinstance(old, dict) else {}, new, {} if now is _ABSENT else now)
        elif (all(isinstance(side, list) or side is _ABSENT for side in (old, new, now))
              and new is not _ABSENT and key not in _POSITIONAL):
            value = _merge_items(*([] if side is _ABSENT else side for side in (old, new, now)))
        else:
            value = new
        if value is not _ABSENT:
            merged[key] = copy.deepcopy(value)
    return merged


def _rules(data: dict):
    dictation = data.get("dictation")
    return dictation.get("apps", []) if isinstance(dictation, dict) else []


def _breaks(data: dict) -> str:
    """Why nobody could dictate with `data`, "" when they could."""
    try:
        config.check(data)
    except ConfigError as err:
        return str(err)
    return ""


# ── Files ──────────────────────────────────────────────────────────────────

CONFIG_HEADER = """\
# ai-toolbox config. Edited by `ai-toolbox settings`; hand edits are fine too.
# Provider types: claude (Claude Code CLI), codex (Codex CLI), gemini (Antigravity
# CLI), openai (OpenAI-compatible endpoint: Ollama, LM Studio...)."""


class Store:
    def __init__(self, config_dir: Path = CONFIG_DIR):
        self.dir = config_dir
        if config_dir == CONFIG_DIR:
            ensure_user_config(config_dir)

    @property
    def commands_dir(self) -> Path:
        return self.dir / "commands"

    @staticmethod
    def _merged(path: Path, data: dict, base: dict | None) -> tuple[dict, dict | None]:
        """What to write and what is there. Without `base`, all of `data` counts as changed."""
        there = config.read_toml(path) if path.exists() else None
        return (data if base is None or there is None else merge(base, data, there)), there

    def config(self) -> dict:
        return config.read_toml(self.dir / "config.toml")

    def save_config(self, data: dict, base: dict | None = None) -> str:
        """`base` is `data` as it was loaded or last saved: what somebody else changed in
        the file since then stays. Returns what could not be saved because of that, ""
        when all was. ConfigError, and nothing written, when the file cannot be read or the
        two edits do not go together."""
        path = self.dir / "config.toml"
        merged, there = self._merged(path, data, base)
        if merged != there:
            self._write_config(path, merged, there)
        if _rules(merged) != _rules(data) != _rules(base or {}):
            return t("the app rules were also changed in the file: close Settings and open it again to "
                     "change them here")
        return ""

    @staticmethod
    def _write_config(path: Path, merged: dict, there: dict | None) -> None:
        if there is not None and (reason := _breaks(merged)) and not _breaks(there):
            raise ConfigError(reason)
        files.write(path, dumps(merged, CONFIG_HEADER))

    def commands(self) -> dict[str, dict]:
        out = {}
        for path in sorted(self.commands_dir.glob("*.toml")):
            out[path.stem] = config.read_toml(path)
        return out

    def save_command(self, command_id: str, data: dict, base: dict | None = None) -> None:
        path = self.commands_dir / f"{command_id}.toml"
        merged, there = self._merged(path, data, base)
        if merged != there:
            files.write(path, dumps(merged))

    def delete_command(self, command_id: str) -> None:
        (self.commands_dir / f"{command_id}.toml").unlink(missing_ok=True)

    def new_command_id(self, name: str) -> str:
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "command"
        candidate, n = base, 2
        while (self.commands_dir / f"{candidate}.toml").exists():
            candidate, n = f"{base}-{n}", n + 1
        return candidate

    def context(self) -> str:
        path = self.dir / "context.md"
        return path.read_text() if path.exists() else ""

    def save_context(self, text: str) -> None:
        files.write(self.dir / "context.md", text)

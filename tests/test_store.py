"""config.toml as Settings writes it: exact, in one piece, and without undoing a hand edit."""

import datetime
import os
import stat
import tomllib
from pathlib import Path

import pytest

from ai_toolbox import config, files, store
from ai_toolbox.store import Store, dumps, merge

# Every kind of table the file has, with its tables inside tables and its inline ones.
FULL = '''
default_provider = "claude"
copy_fallback = false
glossary = []
notifications = "errors"
terminal_classes = ["foot", "kitty"]

[providers.claude]
model = "haiku"

[providers.codex]
model = "gpt-5.6-luna"
reasoning = "low"

[providers.ollama]
type = "openai"
base_url = "http://localhost:11434/v1"
model = "llama3.2"

[dictation]
model = "large-v3-turbo"
cpu_model = "small"
device = "auto"
language = ""
then = ""
idle_unload_minutes = 10
hotwords = ["Hyprland", "D'Arc \\"x\\""]

[[dictation.snippets]]
trigger = "prompt revisar código"
text = """
- [ ] testes

- [ ] nomes
"""

[[dictation.snippets]]
trigger = "assinatura"
text = "  Abraço,\\nEu\\n"
enabled = false

[[dictation.apps]]
app = "chrome-web.whatsapp.com*"
command = "tone-casual"

[[dictation.apps]]
app = "foot"
command = ""

[history]
enabled = true
max_entries = 50

[stats]

[translate]
pair = ["English", "Portuguese (Brazil)"]
languages = ["Spanish"]
literal = { provider = "claude", model = "haiku" }
contextual = { provider = "claude", model = "sonnet" }
'''


# ── Writing ────────────────────────────────────────────────────────────────

def test_a_whole_config_reads_back_the_same_and_still_loads(tmp_path):
    data = tomllib.loads(FULL)
    text = dumps(data, store.CONFIG_HEADER)
    assert tomllib.loads(text) == data
    assert text.count("[[dictation.snippets]]") == 2 and "[[dictation.apps]]" in text
    (tmp_path / "config.toml").write_text(text)
    assert config.load(tmp_path).dictation.snippets[1].text == "  Abraço,\nEu\n"


def test_the_tables_of_a_list_come_after_the_settings_of_their_table():
    data = {"dictation": {"snippets": [{"trigger": "a", "text": "b"}], "then": "x", "apps": []}}
    text = dumps(data)
    assert text.index("then") < text.index("[[dictation.snippets]]")
    assert "apps = []" in text and tomllib.loads(text) == data


@pytest.mark.parametrize("text", [
    "", " ", "\n", "\n\nlines before\n\n\n", "after\n\n", "no end", "tab\tand 'quotes' \"x\"\n",
    "a '''block''' here\n", "ends with a quote\n'", "ends with two\n''", 'three """ double\n"""',
    "back\\slash \\n \\u0041\n", "windows\r\nlines\r\n", "lone\rreturn\nx", "bell\x07\nnull\x00\ndel\x7f\n",
    "del \x7f", "accents ção\nemoji 📝\n", "\u2028 separators \x85\n", "# not a comment\n[not.a.table]\n",
    "{clipboard} $(ls) %s\n", " \n \n"])
def test_a_text_is_kept_to_the_last_character(text):
    data = {"dictation": {"snippets": [{"trigger": "t", "text": text}]}, "top": text,
            "providers": {"x": {"model": text}}, "translate": {"literal": {"model": text}, "n": 1}}
    assert tomllib.loads(dumps(data)) == data


@pytest.mark.parametrize("data", [
    {"empty": {}}, {"a": {"b": {}}}, {"a": {"b": {"c": {"d": 1}}}}, {"a": {"b": [{"c": [{"d": 1}]}]}},
    {"tables": [{"x": 1}, {"x": 2}], "z": 1}, {"mixed": [1, {"x": 2}]}, {"tables": [{}, {"x": {"y": 1}}]},
    {"nested": [[1, 2], []]}, {"numbers": [1.5, 1e300, 1e-7, float("inf"), -3]},
    {"key with space": 1, "ação": {"📝": {"a.b": 2}}, "": 3},
    {"when": datetime.datetime(2026, 12, 28, 10, 5, tzinfo=datetime.UTC),
     "day": datetime.date(2026, 12, 28), "at": datetime.time(7, 30)}])
def test_any_table_reads_back_the_same(data):
    assert tomllib.loads(dumps(data)) == data


# ── Replacing the file ─────────────────────────────────────────────────────

@pytest.fixture
def saved(tmp_path):
    """A Store whose config.toml is a symlink into another folder, like one kept in dotfiles."""
    real = tmp_path / "dotfiles" / "ai.toml"
    real.parent.mkdir()
    real.write_text(FULL)
    real.chmod(0o640)
    folder = tmp_path / "config"
    folder.mkdir()
    (folder / "config.toml").symlink_to("../dotfiles/ai.toml")
    return Store(folder), real


def test_a_symlink_stays_and_its_target_gets_the_content_and_keeps_its_permissions(saved):
    kept, real = saved
    kept.save_config({**kept.config(), "notifications": "off"})
    link = kept.dir / "config.toml"
    assert link.is_symlink() and os.readlink(link) == "../dotfiles/ai.toml"
    assert tomllib.loads(real.read_text())["notifications"] == "off"
    assert stat.S_IMODE(real.stat().st_mode) == 0o640
    assert [p.name for p in real.parent.iterdir()] == ["ai.toml"]
    assert [p.name for p in kept.dir.iterdir()] == ["config.toml"]


def test_a_crash_before_the_end_leaves_the_file_as_it_was(saved, monkeypatch):
    kept, real = saved

    def crash(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr(files.os, "replace", crash)
    with pytest.raises(KeyboardInterrupt):
        kept.save_config({"providers": {"claude": {"model": "opus"}}})
    assert real.read_text() == FULL and [p.name for p in real.parent.iterdir()] == ["ai.toml"]


def test_a_text_that_cannot_be_written_leaves_the_file_as_it_was(saved):
    kept, real = saved
    with pytest.raises(UnicodeEncodeError):
        kept.save_config({"x": "\ud800"})
    assert real.read_text() == FULL


def test_a_full_disk_never_empties_the_file(saved, monkeypatch):
    kept, real = saved

    def full(*_args, **_kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(files.os, "open", full)
    with pytest.raises(OSError, match="space"):
        kept.save_config({"x": 1})
    assert real.read_text() == FULL


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes anywhere")
def test_a_folder_that_takes_no_new_file_gets_the_content_in_place(saved):
    kept, real = saved
    real.parent.chmod(0o500)
    try:
        kept.save_config({"x": 1})
    finally:
        real.parent.chmod(0o700)
    assert tomllib.loads(real.read_text()) == {"x": 1}


def test_a_new_file_is_an_ordinary_one(tmp_path):
    old = os.umask(0o022)
    try:
        Store(tmp_path).save_command("mine", {"name": "Mine", "prompt": "p"})
    finally:
        os.umask(old)
    [made] = (tmp_path / "commands").iterdir()
    assert made.name == "mine.toml" and stat.S_IMODE(made.stat().st_mode) == 0o644


def test_a_private_file_is_only_yours_in_a_folder_that_is_only_yours(tmp_path):
    path = tmp_path / "state" / "x.json"
    files.write_private(path, "one")
    path.chmod(0o644)
    files.write_private(path, "two")
    assert path.read_text() == "two" and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


# ── Edits from two sides ───────────────────────────────────────────────────

def test_only_what_changed_here_replaces_what_is_on_the_disk():
    base = {"a": 1, "b": 1, "t": {"x": 1, "y": 1, "gone": 1}, "removed": 1}
    mine = {"a": 2, "b": 1, "t": {"x": 1, "y": 2, "gone": 1}, "added": 1}
    disk = {"a": 1, "b": 5, "t": {"x": 7, "y": 1, "hand": 1}, "removed": 1, "unknown": {"k": 1}}
    before = [repr(d) for d in (base, mine, disk)]
    assert merge(base, mine, disk) == {
        "a": 2, "b": 5, "t": {"x": 7, "y": 2, "hand": 1}, "unknown": {"k": 1}, "added": 1}
    assert [repr(d) for d in (base, mine, disk)] == before


def test_a_table_deleted_by_hand_comes_back_only_with_what_changed_here():
    base = {"history": {"enabled": True, "max_entries": 9}}
    mine = {"history": {"enabled": False, "max_entries": 9}}
    assert merge(base, base, {}) == {}
    assert merge(base, mine, {}) == {"history": {"enabled": False}}


def test_lists_changed_on_both_sides_keep_both_changes():
    def table(*names):
        return {"snippets": [{"trigger": n} for n in names]}

    assert merge(table("a", "b"), table("a", "b", "here"), table("a", "b", "hand")) == table(
        "a", "b", "here", "hand")
    assert merge(table("a", "b"), table("b"), table("a", "b", "hand")) == table("b", "hand")
    assert merge(table("a", "b"), table("b", "a", "c"), table("a")) == table("a", "c")  # b deleted by hand
    assert merge({"hotwords": ["x"]}, {"hotwords": ["x", "y"]}, {"hotwords": ["z", "y"]}) == {
        "hotwords": ["y", "z"]}


def test_a_list_that_one_side_does_not_have_counts_as_empty():
    assert merge({"l": ["a"]}, {"l": ["a", "b"]}, {}) == {"l": ["b"]}
    assert merge({}, {"l": ["a"]}, {"l": ["b"]}) == {"l": ["a", "b"]}
    assert merge({"l": ["a"]}, {}, {"l": ["a", "b"]}) == {}


def test_the_two_languages_of_the_pair_are_one_value():
    assert merge({"pair": ["A", "B"]}, {"pair": ["C", "B"]}, {"pair": ["D", "B"]}) == {"pair": ["C", "B"]}


def test_a_value_that_changed_type_by_hand_is_not_mixed():
    assert merge({"t": {"x": 1}}, {"t": {"x": 1}}, {"t": 3}) == {"t": 3}
    assert merge({"t": {"x": 1}}, {"t": {"x": 2}}, {"t": 3}) == {"t": {"x": 2}}


def test_saving_with_the_loaded_copy_keeps_a_hand_edit(saved):
    kept, real = saved
    base, mine = kept.config(), kept.config()
    real.write_text(FULL.replace('"errors"', '"off"') + "\n[mine]\nnote = 1\n")
    mine["dictation"]["then"] = "fix-spelling"
    kept.save_config(mine, base)
    data = kept.config()
    assert data["dictation"]["then"] == "fix-spelling"
    assert data["notifications"] == "off" and data["mine"] == {"note": 1}


def test_a_file_without_changes_is_not_rewritten(saved):
    kept, real = saved
    real.write_text("# my notes\n" + FULL)
    kept.save_config(kept.config(), kept.config())
    assert real.read_text().startswith("# my notes")


def test_a_file_that_cannot_be_read_is_not_overwritten(saved):
    kept, real = saved
    base = kept.config()
    real.write_text("half a = ")
    with pytest.raises(config.ConfigError):
        kept.save_config({**base, "notifications": "off"}, base)
    assert real.read_text() == "half a = "


def test_a_merge_that_would_break_the_dictation_is_refused(saved):
    kept, real = saved
    base, mine = kept.config(), kept.config()
    mine["dictation"]["snippets"].append({"trigger": "oi", "text": "from here"})
    real.write_text(FULL + '\n[[dictation.snippets]]\ntrigger = "Oi."\ntext = "by hand"\n')
    before = real.read_text()
    with pytest.raises(config.ConfigError, match="two snippets"):
        kept.save_config(mine, base)
    assert real.read_text() == before


def test_a_dictation_that_was_broken_already_does_not_block_the_rest(saved):
    kept, real = saved
    real.write_text(FULL + "\n[[dictation.apps]]\napp = 3\n")
    base = kept.config()
    kept.save_config({**base, "notifications": "off"}, base)
    assert kept.config()["notifications"] == "off"


def test_a_command_edited_on_both_sides_keeps_both(tmp_path):
    kept, path = Store(tmp_path), tmp_path / "commands" / "x.toml"
    base = {"name": "X", "prompt": "p"}
    kept.save_command("x", base)
    path.write_text('name = "X"\nprompt = "by hand"\n')
    kept.save_command("x", {**base, "name": "Y"}, base)
    assert kept.commands()["x"] == {"name": "Y", "prompt": "by hand"}
    path.unlink()  # deleted by hand: the whole command is written, not only the change
    kept.save_command("x", {**base, "name": "Z"}, base)
    assert kept.commands()["x"] == {"name": "Z", "prompt": "p"}


def test_a_missing_config_is_written_whole(tmp_path):
    kept = Store(tmp_path)
    kept.save_config({"a": 1}, {"a": 1})
    assert kept.config() == {"a": 1} and Path(tmp_path / "config.toml").exists()


def test_two_edits_of_the_app_rules_are_not_mixed():
    """An exception written by hand before a wide rule must not end up after it."""
    wide, exception, other = {"app": "*", "command": "x"}, {"app": "foot", "command": ""}, {"app": "Slack"}
    base, mine = {"apps": [wide]}, {"apps": [wide, other]}
    assert merge(base, mine, {"apps": [exception, wide]}) == {"apps": [exception, wide]}
    assert merge(base, base, {"apps": [exception, wide]}) == {"apps": [exception, wide]}
    assert merge(base, mine, base) == merge(base, mine, mine) == mine

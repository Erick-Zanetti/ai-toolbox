"""What Settings keeps in memory while it is open, against files that change meanwhile."""

import pytest

from ai_toolbox.drafts import Drafts
from ai_toolbox.store import Store

CONFIG = 'notifications = "all"\n[providers.claude]\nmodel = "haiku"\n[dictation]\nthen = "x"\n'
COMMAND = 'name = "X"\nprompt = "p"\n'


@pytest.fixture
def drafts(tmp_path):
    (tmp_path / "commands").mkdir()
    (tmp_path / "commands" / "x.toml").write_text(COMMAND)
    (tmp_path / "config.toml").write_text(CONFIG)
    (tmp_path / "context.md").write_text("me")
    return Drafts(Store(tmp_path))


def test_nothing_is_written_without_a_change(drafts, tmp_path):
    drafts.data.setdefault("stats", {})  # a page that prepares its table
    drafts.settle()
    assert drafts.save() == "" and (tmp_path / "config.toml").read_text() == CONFIG
    drafts.changed("config")
    assert drafts.save() == "" and (tmp_path / "config.toml").read_text() == CONFIG


def test_each_file_gets_its_own_changes_and_keeps_the_hand_edits(drafts, tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(CONFIG.replace('"all"', '"off"') + "[mine]\nkey = 1\n")
    drafts.data["dictation"]["then"] = ""
    drafts.commands["x"]["name"] = "Y"
    drafts.commands["new"] = {"name": "New", "prompt": "q"}
    drafts.context = "me and you"
    for what in ("config", "context", "cmd:x", "cmd:new", "cmd:deleted"):
        drafts.changed(what)
    assert drafts.save() == "" and not drafts.pending
    store = Store(tmp_path)
    assert store.config()["notifications"] == "off" and store.config()["mine"] == {"key": 1}
    assert store.config()["dictation"] == {"then": ""}
    assert store.commands() == {"x": {"name": "Y", "prompt": "p"}, "new": {"name": "New", "prompt": "q"}}
    assert store.context() == "me and you"


def test_a_hand_edit_after_a_save_survives_the_next_one(drafts, tmp_path):
    """What was saved is the new starting point, not what was loaded at first."""
    path = tmp_path / "config.toml"
    drafts.data["notifications"] = "errors"
    drafts.changed("config")
    drafts.save()
    path.write_text(path.read_text().replace('"errors"', '"off"'))
    drafts.data["copy_fallback"] = True
    drafts.changed("config")
    drafts.save()
    assert Store(tmp_path).config()["notifications"] == "off"
    assert Store(tmp_path).config()["copy_fallback"] is True


def test_what_cannot_be_saved_waits_without_stopping_the_rest(drafts, tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("half = ")
    drafts.data["notifications"] = "off"
    drafts.context = "new"
    drafts.changed("config")
    drafts.changed("context")
    assert "config.toml" in drafts.save() and drafts.pending == {"config"}
    assert (tmp_path / "context.md").read_text() == "new" and path.read_text() == "half = "
    path.write_text(CONFIG)
    assert drafts.save() == "" and not drafts.pending
    assert Store(tmp_path).config()["notifications"] == "off"


def test_the_commands_are_the_ones_on_the_disk_with_the_edits_on_top(drafts, tmp_path):
    (tmp_path / "commands" / "x.toml").write_text(COMMAND + 'provider = "claude"\n')
    drafts.commands["x"]["name"] = "Y"
    drafts.data["notifications"] = "off"
    data, commands = drafts.current()
    assert commands == {"x": {"name": "Y", "prompt": "p", "provider": "claude"}}
    assert data["notifications"] == "off"
    (tmp_path / "config.toml").write_text("not toml")
    assert drafts.current() == (drafts.data, drafts.commands)


def test_rules_changed_on_both_sides_hold_back_only_the_rules(drafts, tmp_path):
    path, store = tmp_path / "config.toml", Store(tmp_path)
    path.write_text(CONFIG + '[[dictation.apps]]\napp = "foot"\ncommand = ""\n')
    drafts.data["dictation"]["apps"] = [{"app": "*", "command": "x"}]
    drafts.data["dictation"]["hotwords"] = ["Solr"]
    drafts.changed("config")
    assert "also changed in the file" in drafts.save() and not drafts.pending
    assert store.config()["dictation"] == {"then": "x", "hotwords": ["Solr"],
                                           "apps": [{"app": "foot", "command": ""}]}
    assert drafts.current()[0]["dictation"]["apps"] == [{"app": "foot", "command": ""}]
    drafts.data["notifications"] = "off"
    drafts.changed("config")
    assert drafts.save() == "" and store.config()["notifications"] == "off"

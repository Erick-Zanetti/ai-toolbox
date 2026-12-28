"""Hotwords, snippets, app rules and statistics in config.toml, and their pure rules."""

import pytest

from ai_toolbox import config, hotwords, snippets, styles
from ai_toolbox.snippets import Snippet
from ai_toolbox.styles import AppRule, Choice

BASE = '[providers.claude]\nmodel = "haiku"\n'


@pytest.fixture
def load(tmp_path):
    def write(text=""):
        (tmp_path / "config.toml").write_text(BASE + text)
        return config.load(tmp_path)

    return write


def test_a_config_from_before_these_settings_keeps_the_local_defaults(load):
    cfg = load('[dictation]\nmodel = "large-v3-turbo"\ncpu_model = "small"\nthen = ""\n')
    assert cfg.dictation == config.Dictation()
    assert (cfg.dictation.engine, cfg.dictation.snippets, cfg.dictation.apps) == ("whisper", (), ())
    assert cfg.stats == config.Stats(enabled=True, typing_wpm=40)


def test_the_new_settings_load(load):
    cfg = load('''
[dictation]
engine = "parakeet"
hotwords = ["Hyprland", " hyprland ", "", "Solr"]
hotwords_from_glossary = true
[[dictation.snippets]]
trigger = "prompt revisar código"
text = """- [ ] testes
- [ ] nomes
"""
[[dictation.apps]]
app = "Slack"
command = "tone-professional"
[[dictation.apps]]
app = "foot"
command = ""
enabled = false
[stats]
enabled = false
typing_wpm = 60
''')
    assert cfg.dictation.engine == "parakeet"
    assert cfg.dictation.hotwords == ("Hyprland", "Solr")
    assert cfg.dictation.snippets == (Snippet("prompt revisar código", "- [ ] testes\n- [ ] nomes\n"),)
    assert cfg.dictation.apps == (AppRule("Slack", "tone-professional"), AppRule("foot", "", False))
    assert cfg.stats == config.Stats(False, 60)


@pytest.mark.parametrize(("text", "message"), [
    ('[dictation]\nengine = "cloud"\n', "engine"),
    ('[dictation]\nthen = []\n', "then must be text"),
    ('[dictation]\nmodel = 3\n', "model must be text"),
    ('[dictation]\nidle_unload_minutes = "10"\n', "idle_unload_minutes"),
    ('[dictation]\nhotwords = "Solr"\n', "hotwords"),
    ('[dictation]\nhotwords = [1]\n', "hotwords"),
    ('[dictation]\nhotwords_enabled = "yes"\n', "hotwords_enabled"),
    (f'[dictation]\nhotwords = ["{"x" * 61}"]\n', "longer"),
    (f'[dictation]\nhotwords = {[f"t{n}" for n in range(101)]}\n', "limit"),
    ('[[dictation.snippets]]\ntrigger = " ."\ntext = "x"\n', "trigger"),
    ('[[dictation.snippets]]\ntrigger = "a"\n', "no text"),
    ('[[dictation.snippets]]\ntrigger = "a"\ntext = "x"\nrun = "ls"\n', "unknown keys"),
    ('[[dictation.snippets]]\ntrigger = "Oi"\ntext = "x"\n'
     '[[dictation.snippets]]\ntrigger = "oi."\ntext = "y"\n', "two snippets"),
    ('[[dictation.apps]]\ncommand = "x"\n', "app_id"),
    ('[[dictation.apps]]\napp = "Slack"\n', "needs a command"),
    ('[[dictation.apps]]\napp = "Slack"\ncommand = ""\n'
     '[[dictation.apps]]\napp = "slack"\ncommand = "x"\n', "two app rules"),
    ('[stats]\ntyping_wpm = 0\n', "typing_wpm"),
    ('[stats]\nenabled = "no"\n', "enabled"),
    ('[stats]\ntexts = true\n', "unknown keys"),
])
def test_wrong_settings_are_rejected_with_the_reason(load, text, message):
    with pytest.raises(config.ConfigError, match=message):
        load(text)


# ── Hotwords ───────────────────────────────────────────────────────────────

def test_the_glossary_joins_the_hotwords_only_when_asked():
    words, glossary = ("Hyprland",), ("Titan", "hyprland", "x" * 80)
    assert hotwords.effective(words, glossary, True, False) == ("Hyprland",)
    assert hotwords.effective(words, glossary, True, True) == ("Hyprland", "Titan")
    assert hotwords.effective(words, glossary, False, True) == ()


def test_a_long_glossary_is_cut_at_the_limit():
    glossary = [f"term {n}" for n in range(300)]
    found = hotwords.effective(("Solr",), glossary, True, True)
    assert len(found) == hotwords.MAX_TERMS and found[0] == "Solr"


# ── Snippets ───────────────────────────────────────────────────────────────

SAVED = (Snippet("prompt revisar código", "um\n\n- dois {clipboard} $(ls)\n"),
         Snippet("assinatura", "prompt revisar código"),
         Snippet("desligado", "x", enabled=False))


@pytest.mark.parametrize("spoken", [
    "prompt revisar código", "Prompt revisar código.", "  PROMPT   revisar\ncódigo ?! ",
    "prompt revisar co\u0301digo…"])
def test_the_whole_dictation_finds_its_snippet(spoken):
    assert snippets.find(spoken, SAVED).text == "um\n\n- dois {clipboard} $(ls)\n"


@pytest.mark.parametrize("spoken", [
    "", "...", "prompt revisar", "faz o prompt revisar código", "prompt revisar código agora",
    "prompt, revisar código", "prompt revisar codigo", "desligado"])
def test_anything_else_is_ordinary_speech(spoken):
    assert snippets.find(spoken, SAVED) is None


def test_a_switched_off_snippet_does_not_conflict():
    snippets.check(Snippet("Oi", "a"), [Snippet("oi", "b", enabled=False)])
    snippets.check(Snippet("Oi", "a", enabled=False), [Snippet("oi", "b")])
    with pytest.raises(ValueError, match="two snippets"):
        snippets.check(Snippet("Oi!", "a"), [Snippet("oi", "b")])


# ── App rules ──────────────────────────────────────────────────────────────

RULES = (AppRule("Slack", "tone-professional"),
         AppRule("chrome-web.whatsapp.com*", "tone-casual"),
         AppRule("foot", ""),
         AppRule("firefox", "improve-writing", enabled=False),
         AppRule("chrome-*", "fix-spelling"))


@pytest.mark.parametrize(("then", "app_id", "default", "expected"), [
    ("shorten", "Slack", "fix-spelling", Choice("shorten", "then")),
    ("", "Slack", "fix-spelling", Choice("", "then")),
    (None, "slack", "fix-spelling", Choice("tone-professional", "app", "Slack")),
    (None, "foot", "fix-spelling", Choice("", "app", "foot")),
    (None, "chrome-web.whatsapp.com__-Default", "", Choice("tone-casual", "app", "chrome-web.whatsapp.com*")),
    (None, "chrome-mail", "", Choice("fix-spelling", "app", "chrome-*")),
    (None, "firefox", "fix-spelling", Choice("fix-spelling", "global")),
    (None, "Slackware", "", Choice("", "none")),
    (None, "", "fix-spelling", Choice("fix-spelling", "global")),
    (None, "", "", Choice("", "none")),
])
def test_one_source_decides_the_command(then, app_id, default, expected):
    assert styles.choose(then, app_id, RULES, default) == expected


def test_only_the_star_is_special_in_a_rule():
    assert AppRule("org.app", "x").matches("org.app")
    assert not AppRule("org.app", "x").matches("orgXapp")
    assert not AppRule("[a-z]+", "x").matches("abc")
    assert not AppRule("*", "x").matches("")

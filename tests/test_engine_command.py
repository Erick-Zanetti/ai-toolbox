"""`ai-toolbox engine`: listing, installing and removing the speech engines."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from ai_toolbox import cli, config, dictation, parakeet
from ai_toolbox.download import Cancelled, InstallError


@pytest.fixture
def setup(monkeypatch):
    """Whisper is installed, Parakeet is not, and nothing real can be installed."""

    made = SimpleNamespace(dictation=config.Dictation(), installs=[])
    base = config.Config(default=None, translate=None, context="", terminal_classes=())
    monkeypatch.setattr(cli.config, "load", lambda: replace(base, dictation=made.dictation))
    monkeypatch.setattr(cli, "forward", lambda _argv: pytest.fail("went to the daemon"))
    monkeypatch.setattr(dictation, "whisper_hotwords", lambda: True)
    monkeypatch.setattr(dictation, "has_nvidia", lambda: True)
    monkeypatch.setattr(dictation, "install", lambda gpu: made.installs.append(("whisper", gpu)))
    made.problems = ["runtime not installed", ""]  # before and after the installation
    monkeypatch.setattr(parakeet, "problem", lambda _settings: made.problems[bool(made.installs)])
    monkeypatch.setattr(parakeet, "install", lambda _progress, _cancelled, with_model=True:
                        made.installs.append(("parakeet", with_model)))
    monkeypatch.setattr(parakeet, "remove", lambda: pytest.fail("removed"))
    return made


def run(capsys, *argv):
    try:
        code = cli.main(["engine", *argv])
    except SystemExit as leave:
        code = leave.code
    out, err = capsys.readouterr()
    return code, out, err


# ── list ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("argv", [(), ("list",)])
def test_the_list_shows_what_each_engine_is_and_which_one_is_in_use(setup, capsys, argv):
    code, out, _err = run(capsys, *argv)
    whisper, listed = out.split("parakeet", 1)
    assert code == 0
    assert "installed" in whisper and "selected" in whisper and "MIT" in whisper
    assert "runtime not installed" in listed and "selected" not in listed
    assert "CC-BY-4.0" in listed and "772 MB" in listed and parakeet.SOURCE in listed


def test_the_list_as_json(setup, capsys):
    setup.dictation = config.Dictation(engine="parakeet")
    code, out, _err = run(capsys, "--json")
    whisper, listed = json.loads(out)
    assert code == 0
    assert (whisper["name"], whisper["installed"], whisper["selected"], whisper["hotwords"]) == (
        "whisper", True, False, True)
    assert listed == {
        "name": "parakeet", "title": parakeet.NAME, "installed": False, "problem": "runtime not installed",
        "selected": True, "size_bytes": parakeet.DOWNLOAD_BYTES, "license": "CC-BY-4.0",
        "source": parakeet.SOURCE, "hotwords": True}


def test_an_engine_without_hotwords_says_so(setup, capsys, monkeypatch):
    monkeypatch.setattr(dictation, "whisper_hotwords", lambda: False)
    monkeypatch.setattr(parakeet, "takes_hotwords", lambda _settings: False)
    assert [e["hotwords"] for e in json.loads(run(capsys, "list", "--json")[1])] == [False, False]


def test_a_whisper_that_is_not_installed_yet_will_take_hotwords(setup, capsys, monkeypatch):
    monkeypatch.setattr(dictation, "whisper_hotwords", lambda: None)
    whisper = json.loads(run(capsys, "list", "--json")[1])[0]
    assert (whisper["installed"], whisper["problem"], whisper["hotwords"]) == (False, "not installed", True)


# ── install ────────────────────────────────────────────────────────────────

def test_installing_parakeet_says_what_comes_from_where_before_it_starts(setup, capsys, monkeypatch):
    def install(on_progress, _cancelled, with_model=True):
        setup.installs.append("parakeet")
        before = capsys.readouterr().out
        assert "772 MB" in before and parakeet.SOURCE in before and "CC-BY-4.0" in before
        on_progress("runtime", 0, 100)
        on_progress("model", 300_000_000, 600_000_000)

    monkeypatch.setattr(parakeet, "install", install)
    code, out, _err = run(capsys, "install", "parakeet")
    assert code == 0
    assert "Parakeet is installed" in out and 'engine = "parakeet"' in out


def test_the_progress_stays_on_one_line_of_a_terminal(setup, capsys, monkeypatch):
    def install(on_progress, _cancelled, with_model=True):
        setup.installs.append("parakeet")
        on_progress("runtime", 0, 100)
        on_progress("model", 300_000_000, 600_000_000)
        on_progress("model", 600_000_000, 600_000_000)

    monkeypatch.setattr(parakeet, "install", install)
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True, raising=False)
    out = run(capsys, "install", "parakeet")[1]
    assert "300 of 600 MB (50%)" in out and "600 of 600 MB (100%)" in out
    line = next(part for part in out.split("\n") if "50%" in part)
    assert line.count("\r") == 3 and "100%" in line


def test_the_model_is_left_out_for_a_folder_of_the_user(setup, capsys):
    setup.dictation = config.Dictation(parakeet_dir="/models/mine")
    code, out, _err = run(capsys, "install", "parakeet")
    assert code == 0 and setup.installs == [("parakeet", False)]
    assert "/models/mine" in out and "100 MB" in out and "772 MB" not in out


def test_a_folder_of_the_user_that_lacks_a_file_is_not_called_installed(setup, capsys):
    setup.dictation = config.Dictation(parakeet_dir="/models/mine")
    setup.problems = ["runtime not installed", "/models/mine lacks tokens.txt"]
    code, out, err = run(capsys, "install", "parakeet")
    assert code == 1 and "lacks tokens.txt" in err and "is installed" not in out


def test_an_installed_parakeet_is_not_installed_again(setup, capsys):
    setup.problems = ["", ""]
    code, out, _err = run(capsys, "install", "parakeet")
    assert code == 0 and "already installed" in out and setup.installs == []


@pytest.mark.parametrize("stop", [KeyboardInterrupt(), Cancelled()], ids=["ctrl-c", "cancelled"])
def test_a_cancelled_installation_says_it_can_be_resumed(setup, capsys, monkeypatch, stop):
    def install(*_a, **_k):
        raise stop

    monkeypatch.setattr(parakeet, "install", install)
    code, out, err = run(capsys, "install", "parakeet")
    assert code == 130
    assert "ai-toolbox engine install parakeet" in err and "Traceback" not in err
    assert "is installed" not in out


def test_a_failed_installation_is_an_error_without_a_traceback(setup, capsys, monkeypatch):
    def install(*_a, **_k):
        raise InstallError("no space")

    monkeypatch.setattr(parakeet, "install", install)
    code, _out, err = run(capsys, "install", "parakeet")
    assert (code, err.strip().splitlines()[-1]) == (1, "ai-toolbox: no space")


def test_installing_whisper_runs_its_own_setup_once(setup, capsys, monkeypatch):
    code, out, _err = run(capsys, "install", "whisper")
    assert code == 0 and setup.installs == [] and "already installed" in out
    monkeypatch.setattr(dictation, "whisper_hotwords", lambda: None)
    assert run(capsys, "install", "whisper")[0] == 0
    setup.dictation = config.Dictation(device="cpu")
    assert run(capsys, "install", "whisper")[0] == 0
    assert setup.installs == [("whisper", True), ("whisper", False)]


def test_a_failed_whisper_setup_is_an_error(setup, capsys, monkeypatch):
    def install(_gpu):
        raise dictation.DictationError("no uv")

    monkeypatch.setattr(dictation, "whisper_hotwords", lambda: None)
    monkeypatch.setattr(dictation, "install", install)
    code, _out, err = run(capsys, "install", "whisper")
    assert (code, err.strip()) == (1, "ai-toolbox: no uv")


# ── remove ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("found", "says"), [(True, "removed"), (False, "nothing to remove")])
def test_removing_parakeet(setup, capsys, monkeypatch, found, says):
    monkeypatch.setattr(parakeet, "remove", lambda: found)
    code, out, _err = run(capsys, "remove", "parakeet")
    assert code == 0 and says in out


def test_removing_the_selected_engine_says_what_dictates_next(setup, capsys, monkeypatch):
    setup.dictation = config.Dictation(engine="parakeet")
    monkeypatch.setattr(parakeet, "remove", lambda: True)
    assert "Whisper" in run(capsys, "remove", "parakeet")[1]


# ── usage ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("argv", [
    ("install",), ("remove",), ("install", "cloud"), ("remove", "whisper"), ("start",), ("list", "whisper")],
    ids=" ".join)
def test_wrong_calls_are_usage_errors(setup, capsys, argv):
    code, _out, err = run(capsys, *argv)
    assert code == 2 and err
    assert setup.installs == []


def test_a_broken_config_is_an_error(setup, capsys, monkeypatch):
    def load():
        raise config.ConfigError("config.toml: bad")

    monkeypatch.setattr(cli.config, "load", load)
    code, _out, err = run(capsys, "list")
    assert (code, err.strip()) == (2, "ai-toolbox: config.toml: bad")

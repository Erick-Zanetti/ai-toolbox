"""`ai-toolbox dictate`: its options, and what is refused before it reaches the daemon."""

import pytest

from ai_toolbox import cli


@pytest.fixture
def forwarded(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "forward", lambda argv: calls.append(argv) or True)
    return calls


@pytest.mark.parametrize("argv", [
    ["dictate"], ["dictate", "--then", "fix-spelling"], ["dictate", "--then", ""], ["dictate", "--cancel"],
    ["dictate", "--then", "fix-spelling", "--cancel"], ["dictate", "--paste-last"]])
def test_valid_calls_go_to_the_running_app_as_they_are(forwarded, argv):
    assert cli.main(argv) == 0
    assert forwarded == [argv]


@pytest.mark.parametrize("other", [["--then", "fix-spelling"], ["--then", ""], ["--cancel"],
                                   ["--cancel", "--then", "x"]])
def test_paste_last_goes_alone(forwarded, capsys, other):
    with pytest.raises(SystemExit) as exit_:
        cli.main(["dictate", "--paste-last", *other])
    assert exit_.value.code == 2 and forwarded == []
    assert "--paste-last" in capsys.readouterr().err


def test_then_is_none_when_it_was_not_given():
    assert cli.parse(["dictate"]).then is None
    assert cli.parse(["dictate", "--then", ""]).then == ""


@pytest.mark.parametrize(("argv", "line"), [
    (["dictate"], "dictate"), (["dictate", "--then", "shorten"], "dictate shorten"),
    (["dictate", "--paste-last"], "dictate --paste-last"), (["dictate", "--cancel"], "dictate --cancel")])
def test_the_log_says_which_dictate_it_was(argv, line):
    assert cli.describe(cli.parse(argv)) == line


def test_help_shows_the_options(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    text = capsys.readouterr().out
    assert "--paste-last" in text and "--source" in text

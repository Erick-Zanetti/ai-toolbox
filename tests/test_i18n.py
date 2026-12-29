"""Every string of the interface has its Portuguese line."""

import ast
from pathlib import Path

import pytest

from ai_toolbox import config, i18n

PACKAGE = Path(i18n.__file__).resolve().parent
SOURCES = sorted(PACKAGE.rglob("*.py"))


def _choices(node: ast.expr) -> list[ast.expr]:
    """`"a" if one else "b"` counts as both."""
    return [*_choices(node.body), *_choices(node.orelse)] if isinstance(node, ast.IfExp) else [node]


def _translated(tree: ast.AST):
    """The first argument of every t(...) call."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "t" and node.args:
            yield from _choices(node.args[0])


def _hints(tree: ast.AST):
    """The labels in ("Enter", "copy") pairs: hint_bar() translates them."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(x, "id", "") == "KEYS" for x in node.targets):
            pairs = node.value
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "hint_bar" and node.args:
            pairs = node.args[0]
        else:
            continue
        yield from (pair.elts[1] for pair in ast.walk(pairs) if isinstance(pair, ast.Tuple))


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_every_string_has_a_portuguese_line(path):
    tree = ast.parse(path.read_text())
    used = [*_translated(tree), *_hints(tree)]
    assert [ast.unparse(n) for n in used if isinstance(n, ast.JoinedStr)] == []  # t() cannot look these up
    strings = {n.value for n in used if isinstance(n, ast.Constant) and n.value}
    assert sorted(strings - set(i18n._PT)) == []


def test_the_walk_finds_the_strings():
    tree = ast.parse('t("a"); t("b" "c", n=1); t("d" if x else "e")\n'
                     'hint_bar([("Esc", "f")]); KEYS = [("g", "h")]')
    found = [n.value for n in (*_translated(tree), *_hints(tree))]
    assert sorted(found) == ["a", "bc", "d", "e", "f", "h"]


def test_translations_keep_the_placeholders():
    import string

    def names(text):
        return sorted(name for _, name, _, _ in string.Formatter().parse(text) if name)

    assert [key for key, line in i18n._PT.items() if names(key) != names(line)] == []


def test_the_states_of_the_pill_have_a_portuguese_line():
    tree = ast.parse((PACKAGE / "ui" / "dictation.py").read_text())
    states = next(n.value for n in tree.body if isinstance(n, ast.Assign) and n.targets[0].id == "STATES")
    assert [v.value for v in states.values if v.value not in i18n._PT] == []


def test_every_provider_kind_has_a_name_and_a_portuguese_line():
    tree = ast.parse((PACKAGE / "ui" / "settings.py").read_text())
    kinds = next(ast.literal_eval(n.value) for n in tree.body
                 if isinstance(n, ast.Assign) and n.targets[0].id == "PROVIDER_KINDS")
    assert sorted(kinds) == sorted(config.KINDS)
    assert [name for name in kinds.values() if name not in i18n._PT] == []

import pytest

from ai_toolbox import i18n


@pytest.fixture(autouse=True)
def english(monkeypatch):
    """The tests read the interface in English, whatever the system language is."""
    monkeypatch.setattr(i18n, "_TABLE", {})

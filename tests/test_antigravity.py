"""The Antigravity CLI (`agy`), the provider behind the gemini kind."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import fake_agy
import pytest
from fake_agy import ID

from ai_toolbox import providers
from ai_toolbox.config import Model

MODEL = Model("gemini", "gemini-helium-low", reasoning="high")
INIT = {"event": "init", "conversation_id": ID}
DONE = {"event": "result", "result": {"status": "SUCCESS", "response": "x", "conversation_id": ID}}


def said(text, state="ACTIVE", kind="agent_response"):
    return {"event": "step_update", "step_update": {"step_type": kind, "state": state, "text_delta": text}}


def failed(error, conversation=""):
    return {"event": "result", "result": {"status": "ERROR", "error": error, "conversation_id": conversation}}


@pytest.fixture
def agy(tmp_path, monkeypatch):
    """The folder of a fake agy, the only program there is. Nothing of the real one is near."""
    fake_agy.install(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(providers, "WORKDIR", tmp_path / "work")
    monkeypatch.setattr(providers, "AGY_DATA", tmp_path / "agy-data")
    return tmp_path


def kept(agy) -> list[str]:
    """What is left of the conversations."""
    return sorted(p.name for name in ("conversations", "brain") for p in (agy / "agy-data" / name).glob("*"))


def wait(until, what="it did not happen"):
    limit = time.monotonic() + 5
    while not until():
        assert time.monotonic() < limit, what
        time.sleep(0.01)


def gone(agy):
    """Wait for the conversation to be deleted; it must have been there."""
    wait(lambda: fake_agy.calls(agy, "clean"), "nobody deleted the conversation")
    wait(lambda: not kept(agy), "the conversation is still there")


def test_the_answer_streams_without_the_blank_end(agy):
    fake_agy.plan(agy, INIT, said("the request", "DONE", "user_input"), said("Olá,"), said(" mundo\n"),
                  said("\nfim"), said("\n"), said("", "DONE"), DONE)
    assert list(providers.start(MODEL, "sys", "hi").chunks()) == ["Olá,", " mundo", "\n\nfim"]
    gone(agy)


def test_each_piece_arrives_while_the_rest_is_being_written(agy):
    fake_agy.plan(agy, INIT, said("first"), hang=30)
    run = providers.start(MODEL, "sys", "hi")
    assert next(run.chunks()) == "first"
    run.cancel()
    gone(agy)


def test_lines_of_no_interest_are_skipped(agy):
    fake_agy.plan(agy, "Warning: old version", "3", "null", {"event": "news"}, {"event": "step_update"}, INIT,
                  said("ran", kind="tool"), said("ok"), DONE)
    assert providers.complete(MODEL, "sys", "hi") == "ok"


def test_the_request_goes_on_stdin_and_never_in_the_arguments(agy):
    fake_agy.plan(agy, INIT, said("ok"), DONE)
    providers.complete(MODEL, "be brief", 'secret "ação"\nline 2')
    sent = (agy / "stdin").read_text()
    assert sent.endswith("\n") and sent.count("\n") == 1
    assert json.loads(sent) == {"event": "user", "message": {"content": 'be brief\n\nsecret "ação"\nline 2'}}
    gone(agy)
    assert "secret" not in json.dumps(fake_agy.calls(agy)) and "brief" not in json.dumps(fake_agy.calls(agy))


def test_the_agent_has_no_tools_and_every_tool_is_denied(agy):
    fake_agy.plan(agy, INIT, said("ok"), DONE)
    providers.complete(MODEL, "sys", "hi")
    args = fake_agy.calls(agy)[0]
    options = dict(zip(args[::2], args[1::2], strict=True))
    assert json.loads(options.pop("--settings")) == {"permissions": {"deny": [
        "command(*)", "write_file(*)", "read_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)"]}}
    agent = agy / "work" / ".agents" / "agents" / f"{options.pop('--agent')}.md"
    assert "\ntools: []\n" in agent.read_text()
    assert options == {"--log-file": str(agy / "work" / "agy.log"), "--model": "gemini-helium-low",
                       "--input-format": "stream-json", "--output-format": "stream-json"}


def test_the_agent_file_is_written_only_when_it_has_to_be(agy):
    fake_agy.plan(agy, INIT, said("ok"), DONE)
    providers.complete(MODEL, "sys", "hi")
    [agent] = (agy / "work" / ".agents" / "agents").iterdir()
    text, first = agent.read_text(), agent.stat()
    providers.complete(MODEL, "other", "hi")
    assert agent.stat().st_ino == first.st_ino and agent.stat().st_mtime_ns == first.st_mtime_ns
    agent.write_text("tools: [everything]")
    providers.complete(MODEL, "sys", "hi")
    assert agent.read_text() == text


def test_an_error_is_told_and_leaves_nothing(agy):
    fake_agy.plan(agy, {"event": "init", "conversation_id": ""}, failed("model x is not available"),
                  code=1, stderr="AGY_ERROR {}")
    with pytest.raises(providers.ProviderError, match="^model x is not available$"):
        providers.complete(MODEL, "sys", "hi")


@pytest.mark.parametrize(("error", "shown"), [
    ("model x is not recognized\nAvailable models:\n  A\n  B", "model x is not recognized"),
    ("\n  no network  \n", "no network"), ("", "agy returned an error"), (None, "agy returned an error")])
def test_an_error_is_told_in_one_line(agy, error, shown):
    fake_agy.plan(agy, failed(error), code=1)
    with pytest.raises(providers.ProviderError) as caught:
        providers.complete(MODEL, "sys", "hi")
    assert str(caught.value) == shown


def test_an_error_in_the_middle_of_an_answer_deletes_the_conversation(agy):
    fake_agy.plan(agy, INIT, said("half"), failed("quota exceeded", ID), code=1)
    with pytest.raises(providers.ProviderError, match="quota exceeded"):
        providers.complete(MODEL, "sys", "hi")
    gone(agy)


@pytest.mark.parametrize(("rest", "reason"), [
    ({}, "in the middle"), ({"code": 2, "stderr": "usage\nunknown flag: --agent"}, "^unknown flag: --agent$"),
    ({"code": 3}, "exited 3")])
def test_an_answer_that_just_stops_is_an_error(agy, rest, reason):
    fake_agy.plan(agy, INIT, said("half"), **rest)
    with pytest.raises(providers.ProviderError, match=reason):
        providers.complete(MODEL, "sys", "hi")
    gone(agy)


def test_a_cli_that_leaves_without_reading_the_text_still_says_why(agy):
    fake_agy.plan(agy, deaf=True, code=1, stderr="not signed in")
    with pytest.raises(providers.ProviderError, match="not signed in"):
        providers.complete(MODEL, "sys", "long " * 100_000)


def test_without_the_cli_the_error_names_it(agy, monkeypatch):
    monkeypatch.setenv("PATH", str(agy))
    with pytest.raises(providers.ProviderError, match="'agy' is not installed"):
        providers.start(MODEL, "sys", "hi")


def _alive(agy) -> bool:
    try:
        os.kill(int((agy / "pid").read_text()), 0)
    except ProcessLookupError:
        return False
    return True


def test_a_cancel_in_the_middle_stops_it_and_deletes_the_conversation(agy):
    fake_agy.plan(agy, INIT, said("first"), hang=30)
    run, got = providers.start(MODEL, "sys", "hi"), []
    reader = threading.Thread(target=lambda: got.extend(run.chunks()), daemon=True)
    reader.start()
    wait(lambda: got)
    started = time.monotonic()
    run.cancel()
    assert time.monotonic() - started < 0.5  # the interface calls it
    reader.join(5)
    assert not reader.is_alive() and got == ["first"]
    gone(agy)
    assert not _alive(agy)
    run.cancel()  # again, once it is over


def test_a_cancelled_request_reports_nothing_and_deletes_the_conversation(agy):
    fake_agy.plan(agy, INIT, said("first"), hang=30)
    got, ended = [], []
    handle = providers.stream_in_thread(MODEL, "sys", "hi", got.append, ended.append)
    wait(lambda: got)
    handle.cancel()
    gone(agy)
    assert (got, ended) == (["first"], [])


def test_a_cancel_before_the_id_is_known_deletes_the_conversation_too(agy):
    """agy saves the conversation a moment before it says which one it is."""
    fake_agy.plan(agy, INIT, said("first"), slow_start=0.4, hang=30)
    run = providers.start(MODEL, "sys", "hi")
    wait(lambda: kept(agy))
    started = time.monotonic()
    run.cancel()
    assert list(run.chunks()) == [] and time.monotonic() - started < 0.3  # nobody waits for it
    gone(agy)
    assert not _alive(agy)


def test_a_cancel_does_not_wait_forever_for_the_id(agy, monkeypatch):
    monkeypatch.setattr(providers, "_AGY_ID_WAIT", 0.2)
    fake_agy.plan(agy, slow_start=30)
    run = providers.start(MODEL, "sys", "hi")
    wait(lambda: (agy / "pid").exists() and (agy / "pid").read_text())
    run.cancel()
    wait(lambda: not _alive(agy))


def test_a_run_nobody_reads_deletes_the_conversation_too(agy):
    fake_agy.plan(agy, INIT, said("first"), hang=30)
    run = providers.start(MODEL, "sys", "hi")
    wait(lambda: kept(agy))
    run.cancel()
    gone(agy)


def test_leaving_the_app_waits_for_the_conversation_to_be_deleted(agy):
    fake_agy.plan(agy, INIT, said("first"), hang=30, slow_clean=0.3)
    program = (
        "import sys, threading; from pathlib import Path; from ai_toolbox import providers\n"
        "from ai_toolbox.config import Model\n"
        "providers.WORKDIR, providers.AGY_DATA = map(Path, sys.argv[1:])\n"
        "first = threading.Event()\n"
        "run = providers.stream_in_thread(Model('gemini', 'm'), 's', 'u', lambda _: first.set(), print)\n"
        "first.wait(5); run.cancel()\n")
    subprocess.run([sys.executable, "-c", program, agy / "work", agy / "agy-data"], timeout=10, check=True,
                   env={**os.environ, "PYTHONPATH": str(Path(providers.__file__).parent.parent)})
    assert fake_agy.calls(agy, "clean") and kept(agy) == []


def test_the_answer_does_not_wait_for_the_deletion(agy):
    fake_agy.plan(agy, INIT, said("ok"), DONE, slow_clean=1)
    run = providers.start(MODEL, "sys", "hi")
    list(run.chunks())
    assert kept(agy)
    gone(agy)


@pytest.mark.parametrize("conversation", ["../../work", "", None, 7, f"{ID}/..", "--older-than=0s", ID + "x"])
def test_only_an_id_is_ever_deleted(agy, conversation):
    others = agy / "agy-data" / "brain" / "other"
    others.mkdir(parents=True)
    fake_agy.plan(agy, {"event": "init", "conversation_id": conversation}, said("ok"), DONE | {"result": {
        "status": "SUCCESS", "conversation_id": conversation}})
    before = set(threading.enumerate())
    assert providers.complete(MODEL, "sys", "hi") == "ok"
    for thread in set(threading.enumerate()) - before:
        thread.join(5)
    assert fake_agy.calls(agy, "clean") == []
    assert others.exists() and (agy / "work").exists()


def test_a_deletion_that_fails_is_logged_and_spares_the_answer(agy, capfd):
    fake_agy.plan(agy, INIT, said("ok"), DONE, clean_code=1)
    assert providers.complete(MODEL, "sys", "hi") == "ok"
    wait(lambda: kept(agy) == [f"{ID}.db"])  # what agy refused to delete; the other half went
    logged = []
    wait(lambda: logged.append(capfd.readouterr().err) or ID in "".join(logged))


def test_an_agent_file_that_cannot_be_written_is_told(monkeypatch, tmp_path):
    monkeypatch.setattr(providers, "WORKDIR", tmp_path / "work")
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / ".agents").write_text("a file where the folder goes")
    with pytest.raises(providers.ProviderError, match="agent"):
        providers.start(Model("gemini", "gemini-helium-low"), "sys", "hi")


def test_an_agent_file_that_is_not_text_is_written_again(monkeypatch, tmp_path):
    monkeypatch.setattr(providers, "WORKDIR", tmp_path)
    path = tmp_path / ".agents" / "agents" / "plain-text.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\xfe")
    providers._write_agy_agent()
    assert path.read_text() == providers._AGY_AGENT_FILE

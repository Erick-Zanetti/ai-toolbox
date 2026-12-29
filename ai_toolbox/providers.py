"""Model backends. Text streams back chunk by chunk.

- claude: Claude Code CLI, using its logged-in subscription.
- codex:  Codex CLI, using its logged-in ChatGPT subscription.
- gemini: Antigravity CLI (`agy`), using its logged-in Google account.
- openai: any OpenAI-compatible endpoint (Ollama, LM Studio, llama.cpp, vLLM...).
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import traceback
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path

from . import files
from .config import Model

WORKDIR = Path.home() / ".cache" / "ai-toolbox"
AGY_DATA = Path.home() / ".gemini" / "antigravity-cli"


class ProviderError(Exception):
    pass


# ── CLI providers ──────────────────────────────────────────────────────────

def _claude_argv(model: Model, system: str) -> list[str]:
    # Fresh, tool-less session: no MCP, settings, hooks or saved history,
    # so it starts fast and only ever returns text.
    return [
        "claude", "-p",
        "--model", model.model,
        "--system-prompt", system,
        "--tools", "",
        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--setting-sources", "",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--exclude-dynamic-system-prompt-sections",
        "--output-format", "stream-json", "--include-partial-messages", "--verbose",
    ]


def _codex_argv(model: Model) -> list[str]:
    argv = [
        "codex", "exec", "--skip-git-repo-check", "--ephemeral",
        "-s", "read-only", "-m", model.model,
    ]
    if model.reasoning:
        argv += ["-c", f"model_reasoning_effort={model.reasoning}"]
    return argv + ["-"]


def _claude_chunks(lines: Iterator[str]) -> Iterator[str]:
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "stream_event":
            delta = event["event"].get("delta", {})
            if delta.get("type") == "text_delta":
                yield delta["text"]
        elif event.get("type") == "result" and event.get("is_error"):
            raise ProviderError(event.get("result") or "Claude returned an error")


def _command(model: Model, system: str, user: str) -> tuple[list[str], str]:
    """The arguments and the stdin of a run."""
    if model.type == "claude":
        return _claude_argv(model, system), user
    message = f"{system}\n\n{user}"  # the others have no system prompt flag: instructions go first
    if model.type == "gemini":
        return _agy_argv(model), json.dumps({"event": "user", "message": {"content": message}}) + "\n"
    return _codex_argv(model), message


class CliRun:
    def __init__(self, model: Model, system: str, user: str):
        WORKDIR.mkdir(parents=True, exist_ok=True)
        argv, stdin = _command(model, system, user)
        self.model = model
        self.cancelled = False
        try:
            self._proc = subprocess.Popen(
                argv, cwd=WORKDIR, text=True,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
        except FileNotFoundError as err:
            raise ProviderError(f"'{argv[0]}' is not installed") from err
        with contextlib.suppress(BrokenPipeError):  # it left without reading: chunks() says why
            with self._proc.stdin as pipe:
                pipe.write(stdin)

    def chunks(self) -> Iterator[str]:
        out = self._proc.stdout
        if self.model.type == "claude":
            yield from _claude_chunks(out)
        else:
            yield out.read().strip()
        self._check_end()

    def _check_end(self) -> None:
        code = self._proc.wait()
        if code != 0 and not self.cancelled:
            err = self._proc.stderr.read().strip().splitlines()
            raise ProviderError(err[-1] if err else f"{self.model.provider} exited {code}")

    def cancel(self) -> None:
        self.cancelled = True
        if self._proc.poll() is None:
            self._proc.kill()


# ── Antigravity CLI ────────────────────────────────────────────────────────

# An agent of our own: no tools, and a sixth of the tokens the default one spends.
_AGY_AGENT = "plain-text"
_AGY_AGENT_FILE = f"""\
---
name: {_AGY_AGENT}
description: Answers with text only.
tools: []
subagent: false
mainAgent: true
---
Follow the instructions at the start of the message. Answer with the text they ask for and nothing else.
"""
# The text comes from anywhere, so the tools are denied as well.
_AGY_SETTINGS = {"permissions": {"deny": [
    "command(*)", "write_file(*)", "read_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)"]}}
_AGY_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_AGY_ID_WAIT = 60.0  # it takes about 2 s; killed before that, the conversation stays
_AGY_CLEAN_TIMEOUT = 10.0


def agy(*args: str) -> list[str]:
    """An agy command line. Without a log file of its own each run would leave one more."""
    return ["agy", "--log-file", str(WORKDIR / "agy.log"), *args]


def _agy_argv(model: Model) -> list[str]:
    # The model name carries the reasoning effort: `reasoning` has no use here.
    return agy("--model", model.model, "--agent", _AGY_AGENT, "--settings", json.dumps(_AGY_SETTINGS),
               "--input-format", "stream-json", "--output-format", "stream-json")


def _write_agy_agent() -> None:
    path = WORKDIR / ".agents" / "agents" / f"{_AGY_AGENT}.md"
    try:
        if not path.exists() or path.read_bytes() != _AGY_AGENT_FILE.encode():
            files.write(path, _AGY_AGENT_FILE)
    except OSError as err:
        raise ProviderError(f"could not write the agy agent: {err}") from err


def _agy_events(lines: Iterator[str]) -> Iterator[dict]:
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            yield event


def _agy_chunks(events: Iterator[dict]) -> Iterator[str]:
    """The answer without the blank end agy gives it. Returns whether it is whole."""
    blank = ""
    for event in events:
        if event.get("event") == "step_update":
            step = event.get("step_update") or {}
            if step.get("step_type") != "agent_response":
                continue
            text = blank + (step.get("text_delta") or "")
            blank = text[len(text.rstrip()):]
            if text.strip():
                yield text.rstrip()
        elif event.get("event") == "result":
            result = event.get("result") or {}
            if result.get("status") != "SUCCESS":
                reason = str(result.get("error") or "").strip().splitlines()
                raise ProviderError(reason[0] if reason else "agy returned an error")  # lists come after
            return True
    return False


def _forget(conversation: str) -> None:
    """Delete a conversation agy kept. Its own command leaves the text in brain/."""
    try:
        subprocess.run(agy("conversations", "clean", "--yes", conversation), cwd=WORKDIR,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=_AGY_CLEAN_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        pass  # what is left behind is reported below
    brain, database = AGY_DATA / "brain" / conversation, AGY_DATA / "conversations" / f"{conversation}.db"
    shutil.rmtree(brain, ignore_errors=True)
    if brain.exists() or database.exists():
        print(f"ai-toolbox: agy still keeps conversation {conversation}", file=sys.stderr, flush=True)


class AgyRun(CliRun):
    """agy keeps every conversation and has no switch for it. So a thread reads each run to
    its end, whoever stops listening, and deletes what is left. It is not a daemon thread:
    the app, which may be closing, waits for it."""

    def __init__(self, model: Model, system: str, user: str):
        _write_agy_agent()
        self._events: queue.SimpleQueue[dict | None] = queue.SimpleQueue()
        self._conversation = ""
        super().__init__(model, system, user)
        threading.Thread(target=self._read, daemon=False).start()  # the default is the caller's kind

    def _read(self) -> None:
        try:
            for event in _agy_events(self._proc.stdout):
                if event.get("event") == "init":
                    self._conversation = str(event.get("conversation_id"))
                    if self.cancelled:
                        self._proc.kill()
                self._events.put(event)
        finally:
            self._events.put(None)
            self._proc.wait()
            if _AGY_ID.fullmatch(self._conversation):
                _forget(self._conversation)

    def chunks(self) -> Iterator[str]:
        whole = yield from _agy_chunks(iter(self._events.get, None))
        if whole or self.cancelled:
            return  # agy takes a moment to leave
        self._check_end()
        raise ProviderError("agy stopped in the middle of the answer")

    def cancel(self) -> None:
        """agy saves the conversation just before it says its id. Killed in between, it would
        leave one nobody can name, so until the id is known _read() does the killing."""
        self.cancelled = True
        self._events.put(None)
        if self._conversation:
            super().cancel()
        else:
            late = threading.Timer(_AGY_ID_WAIT, super().cancel)
            late.daemon = True
            late.start()


# ── OpenAI-compatible HTTP ─────────────────────────────────────────────────

_CUT_SHORT = ("length", "content_filter", "error")  # finish reasons of half an answer


def _sse_chunks(lines: Iterator[bytes]) -> Iterator[str]:
    """ProviderError when the answer stops before its end: half a text must not pass for all."""
    ended = False
    for raw in lines:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            continue
        if "error" in event:
            raise ProviderError(str(event["error"].get("message", event["error"])))
        for choice in event.get("choices", []):
            text = (choice.get("delta") or {}).get("content")
            if text:
                yield text
            reason = choice.get("finish_reason")
            if reason in _CUT_SHORT:
                raise ProviderError(f"the answer is not whole ({reason})")
            ended = ended or bool(reason)
    if not ended:
        raise ProviderError("the server stopped in the middle of the answer")


class HttpRun:
    def __init__(self, model: Model, system: str, user: str):
        self.model = model
        self.cancelled = False
        headers = {"Content-Type": "application/json"}
        key = os.environ.get(model.api_key_env or "", "")
        if key:
            headers["Authorization"] = f"Bearer {key}"
        body = {
            "model": model.model,
            "stream": True,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
        }
        request = urllib.request.Request(
            model.base_url.rstrip("/") + "/chat/completions",
            data=json.dumps(body).encode(), headers=headers, method="POST",
        )
        try:
            self._response = urllib.request.urlopen(request, timeout=120)
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", "replace")[:300]
            raise ProviderError(f"{model.provider}: HTTP {err.code} {detail}") from err
        except (urllib.error.URLError, OSError) as err:
            raise ProviderError(f"{model.provider}: {getattr(err, 'reason', err)}") from err

    def chunks(self) -> Iterator[str]:
        try:
            yield from _sse_chunks(self._response)
        except (OSError, ValueError, ProviderError) as err:
            if not self.cancelled:
                raise ProviderError(f"{self.model.provider}: {err}") from err
        finally:
            self._response.close()

    def cancel(self) -> None:
        """Hang up. Closing the response instead would wait for the thread that reads
        it, and so for the server; that thread closes it when its reading ends."""
        self.cancelled = True
        try:
            with socket.socket(fileno=os.dup(self._response.fileno())) as connection:
                connection.shutdown(socket.SHUT_RDWR)
        except (OSError, ValueError, AttributeError):  # over already, the connection is gone
            pass


# ── Entry points ───────────────────────────────────────────────────────────

def start(model: Model, system: str, user: str) -> CliRun | HttpRun:
    if model.type in ("claude", "codex"):
        return CliRun(model, system, user)
    if model.type == "gemini":
        return AgyRun(model, system, user)
    if model.type == "openai":
        return HttpRun(model, system, user)
    raise ProviderError(f"unknown provider type '{model.type}'")


def complete(model: Model, system: str, user: str) -> str:
    return "".join(start(model, system, user).chunks()).strip()


def stream_in_thread(
    model: Model,
    system: str,
    user: str,
    on_chunk: Callable[[str], None],
    on_done: Callable[[str | None], None],
):
    """Start a request on a worker thread; on_done gets an error message or None.
    Callbacks run on the worker thread: GTK callers wrap them in GLib.idle_add.
    Connecting happens on the worker too, so the UI never blocks."""

    class Handle:
        run = None
        cancelled = False

        def cancel(self) -> None:
            self.cancelled = True
            if self.run:
                self.run.cancel()

    handle = Handle()

    def work() -> None:
        try:
            handle.run = start(model, system, user)
            if handle.cancelled:
                handle.run.cancel()
                return
            for chunk in handle.run.chunks():
                if handle.cancelled:
                    return
                on_chunk(chunk)
        except Exception as err:  # shown, whatever it is: somebody waits for the end
            if not handle.cancelled:
                if not isinstance(err, ProviderError):
                    traceback.print_exception(err)
                on_done(str(err) or type(err).__name__)
            return
        if not handle.cancelled:
            on_done(None)

    threading.Thread(target=work, daemon=True).start()
    return handle

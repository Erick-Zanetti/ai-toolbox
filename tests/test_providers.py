"""Providers that are cancelled, or stop, in the middle of an answer."""

import http.server
import threading
import time

import pytest

from ai_toolbox import config, providers


def test_cancelling_an_http_reply_does_not_wait_for_the_server():
    first, go_on = threading.Event(), threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'data: {"choices":[{"delta":{"content":"a"}}]}\n\n')
            go_on.wait(5)  # thinking

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    model = config.Model("local", "tiny", kind="openai",
                         base_url=f"http://127.0.0.1:{server.server_port}/v1")
    run = providers.start(model, "sys", "hi")
    got = []

    def read():
        for chunk in run.chunks():
            got.append(chunk)
            first.set()

    reader = threading.Thread(target=read, daemon=True)
    try:
        reader.start()
        assert first.wait(5)
        time.sleep(0.1)  # the reader is waiting for the next piece
        started = time.monotonic()
        run.cancel()
        assert time.monotonic() - started < 1
        reader.join(2)
        assert not reader.is_alive() and got == ["a"]
        run.cancel()  # again, once it is over
    finally:
        go_on.set()
        server.shutdown()


def _sse(*events):
    return iter([f"data: {event}\n".encode() for event in events])


PART = '{"choices": [{"delta": {"content": "half"}, "finish_reason": null}]}'


@pytest.mark.parametrize("last", ["[DONE]", '{"choices": [{"delta": {}, "finish_reason": "stop"}]}'])
def test_an_answer_that_ends_is_whole(last):
    assert "".join(providers._sse_chunks(_sse(PART, last))) == "half"


@pytest.mark.parametrize(("events", "reason"), [
    ((PART,), "in the middle"), ((), "in the middle"),
    ((PART, '{"choices": [{"delta": {}, "finish_reason": "length"}]}', "[DONE]"), "not whole .length"),
    ((PART, '{"choices": [{"delta": {}, "finish_reason": "error"}]}'), "not whole .error")])
def test_an_answer_cut_short_is_an_error(events, reason):
    with pytest.raises(providers.ProviderError, match=reason):
        list(providers._sse_chunks(_sse(*events)))


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_a_cli_that_leaves_without_reading_the_text_still_says_why(tmp_path, monkeypatch, kind):
    program = tmp_path / kind
    program.write_text("#!/bin/sh\necho 'please log in' >&2\nexit 1\n")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(providers, "WORKDIR", tmp_path / "work")
    with pytest.raises(providers.ProviderError, match="please log in"):
        providers.complete(config.Model(kind, "m"), "sys", "long " * 100_000)

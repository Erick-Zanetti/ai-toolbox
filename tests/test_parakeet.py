"""Installing, finding and removing Parakeet, against a small local server."""

import hashlib
import threading
from collections import namedtuple
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ai_toolbox import config, download, parakeet

BODY = bytes(range(256)) * 400  # 100 KB
SIZE = len(BODY)
SHA = hashlib.sha256(BODY).hexdigest()


@pytest.fixture
def server():
    """Serves `files`. `mode`: "" (honours Range), "no-range", "wrong-range", "refuse-range" or "cut"."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            made.requests.append((self.path, dict(self.headers)))
            body = made.files.get(self.path.rsplit("/", 1)[-1])
            if body is None:
                self.send_error(404)
                return
            asked = self.headers.get("Range")
            start = int(asked.removeprefix("bytes=").removesuffix("-")) if asked else 0
            if asked and made.mode == "refuse-range":
                self.send_error(416)
                return
            partial = asked and made.mode != "no-range"
            if made.mode == "wrong-range":
                start = 0
            self.send_response(206 if partial else 200)
            data = body[start:] if partial else body
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data[:len(data) // 2] if made.mode == "cut" else data)

        def log_message(self, *_):
            pass

    made = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    made.requests, made.files, made.mode = [], {"model.onnx": BODY}, ""
    made.url = f"http://127.0.0.1:{made.server_port}"
    threading.Thread(target=made.serve_forever, args=(0.01,), daemon=True).start()
    yield made
    made.shutdown()
    made.server_close()


def fetch(server, target, on_bytes=lambda _n: None, cancelled=None, size=SIZE, sha256=SHA):
    download.fetch(f"{server.url}/model.onnx", target, size, sha256, on_bytes, cancelled or threading.Event())


# ── One file ───────────────────────────────────────────────────────────────

def test_a_file_arrives_whole_and_leaves_no_partial_copy(server, tmp_path):
    seen = []
    fetch(server, tmp_path / "model.onnx", seen.append)
    assert (tmp_path / "model.onnx").read_bytes() == BODY
    assert [p.name for p in tmp_path.iterdir()] == ["model.onnx"]
    assert seen == sorted(seen) and seen[-1] == len(BODY)


def test_the_request_says_nothing_about_the_user(server, tmp_path):
    fetch(server, tmp_path / "model.onnx")
    headers = server.requests[0][1]
    assert headers["User-Agent"] == "ai-toolbox"
    assert set(headers) <= {"User-Agent", "Host", "Accept-Encoding", "Connection"}


def test_a_partial_file_is_continued(server, tmp_path):
    (tmp_path / "model.onnx.part").write_bytes(BODY[:3000])
    seen = []
    fetch(server, tmp_path / "model.onnx", seen.append)
    assert server.requests[0][1]["Range"] == "bytes=3000-"
    assert min(seen) > 3000
    assert (tmp_path / "model.onnx").read_bytes() == BODY


@pytest.mark.parametrize("mode", ["no-range", "wrong-range", "refuse-range"])
def test_a_server_that_does_not_continue_starts_the_file_again(server, tmp_path, mode):
    server.mode = mode
    (tmp_path / "model.onnx.part").write_bytes(b"x" * 3000)
    fetch(server, tmp_path / "model.onnx")
    assert (tmp_path / "model.onnx").read_bytes() == BODY


def test_a_complete_partial_file_is_not_asked_for_again(server, tmp_path):
    (tmp_path / "model.onnx.part").write_bytes(BODY)
    fetch(server, tmp_path / "model.onnx")
    assert server.requests == []
    assert (tmp_path / "model.onnx").read_bytes() == BODY


def test_a_partial_file_that_is_too_long_is_thrown_away(server, tmp_path):
    (tmp_path / "model.onnx.part").write_bytes(BODY + b"x")
    fetch(server, tmp_path / "model.onnx")
    assert (tmp_path / "model.onnx").read_bytes() == BODY


def test_a_damaged_file_is_deleted(server, tmp_path):
    with pytest.raises(download.InstallError, match="SHA-256"):
        fetch(server, tmp_path / "model.onnx", sha256="0" * 64)
    assert list(tmp_path.iterdir()) == []


def test_a_file_bigger_than_announced_is_stopped_and_deleted(server, tmp_path):
    with pytest.raises(download.InstallError, match="bigger"):
        fetch(server, tmp_path / "model.onnx", size=100)
    assert list(tmp_path.iterdir()) == []


def test_a_cut_connection_keeps_the_partial_file(server, tmp_path):
    server.mode = "cut"
    with pytest.raises(download.InstallError, match="resume"):
        fetch(server, tmp_path / "model.onnx")
    assert (tmp_path / "model.onnx.part").read_bytes() == BODY[:len(BODY) // 2]
    server.mode = ""
    fetch(server, tmp_path / "model.onnx")
    assert (tmp_path / "model.onnx").read_bytes() == BODY


def test_cancelling_keeps_the_partial_file(server, tmp_path, monkeypatch):
    monkeypatch.setattr(download, "CHUNK", 1000)
    cancelled = threading.Event()
    with pytest.raises(download.Cancelled):
        fetch(server, tmp_path / "model.onnx", lambda n: n >= 5000 and cancelled.set(), cancelled)
    part = (tmp_path / "model.onnx.part").read_bytes()
    assert 5000 <= len(part) < len(BODY) and BODY.startswith(part)
    assert not (tmp_path / "model.onnx").exists()


def test_a_cancelled_download_does_not_start(server, tmp_path):
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(download.Cancelled):
        fetch(server, tmp_path / "model.onnx", cancelled=cancelled)
    assert server.requests == []


def test_a_missing_file_and_a_dead_server_are_plain_errors(server, tmp_path):
    server.files = {}
    with pytest.raises(download.InstallError, match="404"):
        fetch(server, tmp_path / "model.onnx")
    with pytest.raises(download.InstallError, match="model.onnx"):
        download.fetch("http://127.0.0.1:9/model.onnx", tmp_path / "model.onnx", 1, SHA, print,
                       threading.Event())


# ── The whole installation ─────────────────────────────────────────────────

FAKE_UV = """#!/bin/sh
echo "$@" >> "{log}"
[ -n "$UV_FAILS" ] && [ "$1" = "$UV_FAILS" ] && {{ echo "warning" >&2; echo "no wheel found" >&2; exit 1; }}
[ -n "$UV_SLOW" ] && [ "$1" = "$UV_SLOW" ] && exec sleep 30
if [ "$1" = venv ]; then
  for folder; do :; done
  mkdir -p "$folder/bin"
  printf '#!/bin/sh\\nexit ${{BROKEN:-0}}\\n' > "$folder/bin/python"
  chmod +x "$folder/bin/python"
else
  mkdir -p "$(dirname "$(dirname "$5")")/lib/python3.12/site-packages/sherpa_onnx"
fi
"""


@pytest.fixture
def home(monkeypatch, tmp_path, server):
    """An empty data folder, a fake uv and a model of five small files."""
    data = tmp_path / "data"
    monkeypatch.setattr(parakeet, "DATA_DIR", data)
    monkeypatch.setattr(parakeet, "VENV", data / "parakeet-venv")
    monkeypatch.setattr(parakeet, "MODEL_DIR", data / "models" / parakeet.MODEL_DIR.name)
    monkeypatch.setattr(parakeet, "MODEL_URL", server.url)
    server.files = {f.name: f.name.encode() * 50 for f in parakeet.MODEL_FILES}
    monkeypatch.setattr(parakeet, "MODEL_FILES", tuple(
        parakeet.ModelFile(name, len(body), hashlib.sha256(body).hexdigest())
        for name, body in server.files.items()))
    uv, log = tmp_path / "uv", tmp_path / "uv.log"
    uv.write_text(FAKE_UV.format(log=log))
    uv.chmod(0o755)
    monkeypatch.setattr(parakeet.shutil, "which", lambda name: str(uv) if name == "uv" else None)
    return data


def install(**kw):
    seen = []
    parakeet.install(lambda *step: seen.append(step), kw.pop("cancelled", threading.Event()), **kw)
    return seen


def settings(**kw):
    return config.Dictation(engine="parakeet", **kw)


def test_the_pinned_files_add_up_to_the_announced_size():
    assert len({f.name for f in parakeet.MODEL_FILES}) == 5
    assert all(len(f.sha256) == 64 and int(f.sha256, 16) for f in parakeet.MODEL_FILES)
    assert parakeet.MODEL_BYTES == sum(f.size for f in parakeet.MODEL_FILES) == 671_724_799
    assert parakeet.REVISION in parakeet.MODEL_URL


def test_after_the_installation_parakeet_is_ready(home, server):
    assert parakeet.problem(settings()) == "runtime not installed"
    seen = install()
    assert parakeet.problem(settings()) == ""
    assert parakeet.model_dir(settings()) == home / "models" / "parakeet-tdt-0.6b-v3-int8"
    assert sorted(p.name for p in parakeet.MODEL_DIR.iterdir()) == sorted(server.files)
    total = sum(len(b) for b in server.files.values())
    assert [s for s in seen if s[0] == "model"][-1] == ("model", total, total)
    assert [stage for stage, *_ in seen].index("model") > 0 and seen[0][0] == "runtime"
    assert not list(home.rglob("*.part"))


def test_the_runtime_goes_into_its_own_venv_with_a_pinned_version(home):
    install()
    create, packages = (home.parent / "uv.log").read_text().splitlines()
    assert "--python 3.12" in create
    assert packages.endswith("sherpa-onnx==2.0.4 numpy")
    assert not (home / "stt-venv").exists()


def test_installing_again_only_fetches_what_is_missing(home, server):
    install()
    (parakeet.MODEL_DIR / "tokens.txt").unlink()
    assert parakeet.problem(settings()) == "model not installed"
    server.requests.clear()
    install()
    assert [path for path, _ in server.requests] == ["/tokens.txt"]
    assert len((home.parent / "uv.log").read_text().splitlines()) == 2


def test_only_the_runtime_is_installed_for_a_folder_of_your_own(home, server, tmp_path):
    install(with_model=False)
    assert server.requests == []
    assert not parakeet.MODEL_DIR.exists()


def test_a_full_disk_stops_before_anything_is_written(home, monkeypatch, server):
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(parakeet.shutil, "disk_usage", lambda _path: usage(0, 0, 1_000_000))
    with pytest.raises(parakeet.InstallError, match="1 MB free"):
        install()
    assert server.requests == [] and list(home.iterdir()) == []


def test_what_is_already_there_does_not_count_for_the_disk_space(home, monkeypatch):
    install()
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(parakeet.shutil, "disk_usage",
                        lambda _path: usage(0, 0, parakeet.SPARE_BYTES))
    install()


def test_a_failed_runtime_leaves_none_behind(home, monkeypatch):
    monkeypatch.setenv("UV_FAILS", "pip")
    with pytest.raises(parakeet.InstallError, match="no wheel found"):
        install()
    assert parakeet.problem(settings()) == "runtime not installed"
    monkeypatch.delenv("UV_FAILS")
    install()
    assert parakeet.problem(settings()) == ""


def test_a_runtime_that_does_not_start_is_not_installed(home, monkeypatch):
    monkeypatch.setenv("BROKEN", "3")
    with pytest.raises(parakeet.InstallError, match="sherpa-onnx"):
        install()
    assert parakeet.problem(settings()) == "runtime not installed"


def test_without_uv_the_error_says_where_to_get_it(home, monkeypatch):
    monkeypatch.setattr(parakeet.shutil, "which", lambda _name: None)
    with pytest.raises(parakeet.InstallError, match="docs.astral.sh/uv"):
        install()


def test_cancelling_the_runtime_stops_uv(home, monkeypatch):
    monkeypatch.setenv("UV_SLOW", "pip")
    cancelled = threading.Event()
    threading.Timer(0.3, cancelled.set).start()
    with pytest.raises(parakeet.Cancelled):
        install(cancelled=cancelled)
    assert parakeet.problem(settings()) == "runtime not installed"


def test_a_damaged_model_file_stops_the_installation(home, server):
    server.files["joiner.int8.onnx"] = b"y" * len(server.files["joiner.int8.onnx"])
    with pytest.raises(parakeet.InstallError, match="joiner.int8.onnx"):
        install()
    assert parakeet.problem(settings()) == "model not installed"


def test_two_installations_do_not_run_at_the_same_time(home):
    errors = []

    def second(*_):
        if not errors:
            with pytest.raises(parakeet.InstallError, match="already running") as failure:
                install()
            errors.append(failure)

    parakeet.install(second, threading.Event())
    assert len(errors) == 1
    install()


def test_a_disk_error_is_an_install_error(home, monkeypatch):
    home.write_text("a file where the folder goes")
    with pytest.raises(parakeet.InstallError):
        install()


# ── A folder of the user's ─────────────────────────────────────────────────

@pytest.fixture
def own_folder(tmp_path):
    folder = tmp_path / "own"
    folder.mkdir()
    for name in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
        (folder / name).write_text("mine")
    return folder


def test_a_folder_of_the_user_is_used_as_it_is(home, own_folder):
    install(with_model=False)
    mine = settings(parakeet_dir=str(own_folder))
    assert parakeet.model_dir(mine) == own_folder
    assert parakeet.problem(mine) == ""
    assert parakeet.takes_hotwords(mine) is False
    (own_folder / "bpe.vocab").write_text("")
    assert parakeet.takes_hotwords(mine) is True


def test_a_folder_that_lacks_a_file_is_named(home, own_folder):
    install(with_model=False)
    (own_folder / "joiner.int8.onnx").unlink()
    assert parakeet.problem(settings(parakeet_dir=str(own_folder))) == f"{own_folder} lacks joiner.int8.onnx"


def test_a_home_folder_can_be_written_with_a_tilde(home, own_folder, monkeypatch):
    monkeypatch.setenv("HOME", str(own_folder.parent))
    assert parakeet.model_dir(settings(parakeet_dir="~/own")) == own_folder


# ── Removing ───────────────────────────────────────────────────────────────

def test_removing_deletes_our_copies_and_nothing_else(home, own_folder):
    install()
    (home / "stt-venv").mkdir()
    (home / "models" / "other").mkdir()
    assert parakeet.remove() is True
    assert sorted(p.name for p in home.iterdir()) == ["models", "stt-venv"]
    assert [p.name for p in (home / "models").iterdir()] == ["other"]
    assert len(list(own_folder.iterdir())) == 4
    assert parakeet.remove() is False


def test_removing_a_link_keeps_the_folder_it_points_to(home, own_folder):
    parakeet.MODEL_DIR.parent.mkdir(parents=True)
    parakeet.MODEL_DIR.symlink_to(own_folder)
    assert parakeet.remove() is True
    assert not parakeet.MODEL_DIR.is_symlink()
    assert len(list(own_folder.iterdir())) == 4


def test_removing_also_deletes_an_unfinished_installation(home, server):
    server.mode = "cut"
    with pytest.raises(parakeet.InstallError):
        install()
    assert list(home.rglob("*.part"))
    assert parakeet.remove() is True
    assert not list(home.rglob("*.part"))

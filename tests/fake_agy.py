"""A stand-in for the Antigravity CLI: it answers what plan.json says and, like the real
one, keeps every conversation in its data folder."""

import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent  # the script is in HERE/bin
DATA = HERE / "agy-data"
ID = "3f0c7a52-6f0e-4a54-9b0e-2c8f5c1d7e11"


def install(folder: Path) -> None:
    script = folder / "bin" / "agy"
    script.parent.mkdir(parents=True)
    script.write_text(f"#!{sys.executable} -IS\n{Path(__file__).read_text()}")
    script.chmod(0o755)
    plan(folder)


def plan(folder: Path, *lines, **rest) -> None:
    """`lines` are what it prints: events, or text as it is. `rest`: code, stderr, hang,
    deaf (leaves without reading), slow_start (between saving and the first line), models,
    slow_clean and clean_code."""
    printed = [line if isinstance(line, str) else json.dumps(line) for line in lines]
    (folder / "plan.json").write_text(json.dumps({"lines": printed, **rest}))


def calls(folder: Path, word: str = "") -> list[list[str]]:
    """The arguments of each run so far, or of those with `word` among them."""
    path = folder / "calls"
    found = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    return [args for args in found if not word or word in args]


def _clean(todo: dict, conversation: str) -> int:
    time.sleep(todo.get("slow_clean", 0))
    if not todo.get("clean_code"):
        (DATA / "conversations" / f"{conversation}.db").unlink()
    return todo.get("clean_code", 0)


def _answer(todo: dict) -> int:
    if not todo.get("deaf"):
        (HERE / "stdin").write_text(sys.stdin.read())
        (HERE / "pid").write_text(str(os.getpid()))
        for path in (DATA / "conversations" / f"{ID}.db", DATA / "brain" / ID / "logs" / "transcript.jsonl"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("the text")
        time.sleep(todo.get("slow_start", 0))
    for line in todo["lines"]:
        print(line, flush=True)
    time.sleep(todo.get("hang", 0))
    print(todo.get("stderr", ""), file=sys.stderr)
    return todo.get("code", 0)


def main() -> int:
    args, todo = sys.argv[1:], json.loads((HERE / "plan.json").read_text())
    with (HERE / "calls").open("a") as fh:
        fh.write(json.dumps(args) + "\n")
    if "conversations" in args:
        return _clean(todo, args[-1])
    if "models" in args:
        print(todo.get("models", ""), end="", flush=True)
        time.sleep(todo.get("hang", 0))
        return todo.get("code", 0)
    return _answer(todo)


if __name__ == "__main__":
    sys.exit(main())

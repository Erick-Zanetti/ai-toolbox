"""Compare the dictation engines on the same local recordings.

  python3 scripts/benchmark_stt.py <manifest.json> [--engines whisper,parakeet]
      [--device auto|cuda|cpu] [--hotwords] [--cold 3] [--repeat 1] [--out <folder>]

It runs the app's own engine code, so the numbers are what a dictation gets.
Each engine is measured alone: cold (the model is loaded for the request) and
warm. The report goes to <out>/report.md and <out>/report.json; the JSON holds
the texts, reference and heard. Nothing is recorded or sent anywhere, and
nothing is installed: an engine that is missing is listed as not measured.

Manifest: {"samples": [{"audio": "pt-01.wav", "text": "what is said",
"language": "pt" | "en" | "mixed", "terms": ["Kubernetes"], "voice": "human"}]}
Audio is 16 kHz mono 16-bit WAV, beside the manifest. See docs/benchmark."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import re
import statistics
import subprocess
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ai_toolbox import config, dictation, parakeet
from ai_toolbox.transcript import Transcript

P95_MIN_SAMPLES = 20
ENGINES = ("whisper", "parakeet")
PACKAGES = {"whisper": ("faster-whisper", "ctranslate2"), "parakeet": ("sherpa-onnx",)}


# ── Scoring ────────────────────────────────────────────────────────────────

def words(text: str) -> list[str]:
    """What the word error rate compares: no case, no punctuation. Numbers stay as
    written, so "25" against "twenty five" counts as errors for every engine."""
    flat = unicodedata.normalize("NFC", text).casefold()
    return re.sub(r"[^\w\s]|_", " ", flat).split()


def edits(reference: list[str], heard: list[str]) -> int:
    """Words to insert, delete or replace to turn one into the other."""
    row = list(range(len(heard) + 1))
    for i, expected in enumerate(reference, 1):
        above, row = row, [i]
        for j, word in enumerate(heard, 1):
            row.append(min(above[j] + 1, row[-1] + 1, above[j - 1] + (expected != word)))
    return row[-1]


def has_term(term: str, text: str, any_case: bool = False) -> bool:
    flags = re.IGNORECASE if any_case else 0
    return re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text, flags) is not None


def percentile_95(values: list[float]) -> float | None:
    """Nearest rank; None below 20 values, where it would just be the maximum."""
    if len(values) < P95_MIN_SAMPLES:
        return None
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


def accuracy(rows: list[dict]) -> dict:
    """Over all the words, so long clips weigh more than short ones."""
    total = sum(len(words(r["text"])) for r in rows)
    wrong = sum(edits(words(r["text"]), words(r["heard"])) for r in rows)
    terms = [(term, r["heard"]) for r in rows for term in r.get("terms", [])]
    return {
        "clips": len(rows),
        "words": total,
        "word_error_rate": wrong / total if total else None,
        "terms": len(terms),
        "terms_as_written": sum(has_term(term, heard) for term, heard in terms),
        "terms_any_case": sum(has_term(term, heard, any_case=True) for term, heard in terms),
    }


def groups(rows: list[dict]) -> dict[str, list[dict]]:
    """By language and voice: a synthetic voice says little about a person's."""
    found: dict[str, list[dict]] = {}
    for row in rows:
        found.setdefault(f"{row.get('language', '?')}, {row.get('voice', 'unknown')} voice", []).append(row)
    return found


# ── Measuring ──────────────────────────────────────────────────────────────

def peak_ram_mib(pid: int) -> float | None:
    try:
        status = Path(f"/proc/{pid}/status").read_text()
    except OSError:
        return None
    found = re.search(r"VmHWM:\s+(\d+) kB", status)
    return int(found[1]) / 1024 if found else None


def vram_mib(pid: int) -> float | None:
    try:
        out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,used_memory",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in out.stdout.splitlines():
        found = re.fullmatch(r"\s*(\d+)\s*,\s*(\d+)\s*", line)
        if found and int(found[1]) == pid:
            return float(found[2])
    return None


def highest(*values: float | None) -> float | None:
    known = [v for v in values if v is not None]
    return max(known) if known else None


class WrongEngine(Exception):
    """Something else than what is being measured answered."""


def measure(name: str, samples: list[dict], folder: Path, settings: config.Dictation,
            terms: tuple[str, ...], cold: int, repeat: int) -> dict:
    fallbacks: list[str] = []
    engine = dictation.Engine(settings)
    engine.hotwords = terms
    engine.on_fallback = engine.on_engine_fallback = fallbacks.append
    ram = vram = None

    def ask(sample: dict) -> tuple[float, Transcript]:
        nonlocal ram, vram
        started = time.perf_counter()
        answer = engine.transcribe(folder / sample["audio"])
        elapsed = time.perf_counter() - started
        if answer.engine != name:
            raise WrongEngine(fallbacks[-1] if fallbacks else f"{answer.engine} answered")
        ram = highest(ram, peak_ram_mib(engine.pid))
        vram = highest(vram, vram_mib(engine.pid) if answer.device == "cuda" else None)
        return elapsed, answer

    try:
        cold_s, load_s = [], []
        for _ in range(cold):
            engine.close()
            elapsed, answer = ask(samples[0])
            cold_s.append(elapsed)
            load_s.append(answer.load_s)
        ask(samples[0])  # the first request after loading is not a warm one
        rows, warm_s, audio_s = [], [], 0.0
        for sample in samples:
            for _ in range(repeat):
                elapsed, answer = ask(sample)
                warm_s.append(elapsed)
                audio_s += answer.audio_s
            rows.append({**sample, "heard": answer.text, "detected_language": answer.language,
                         "audio_s": answer.audio_s, "warm_s": elapsed})
    finally:
        engine.close()

    return {
        "engine": name, "model": answer.model, "device": answer.device,
        "quantization": dictation.quantization(answer), "versions": versions(name),
        "hotwords": len(terms), "hotwords_result": answer.hotwords, "fallbacks": fallbacks,
        "cold": {"runs": len(cold_s), "median_s": statistics.median(cold_s) if cold_s else None,
                 "load_median_s": statistics.median(load_s) if load_s else None},
        "warm": {"runs": len(warm_s), "median_s": statistics.median(warm_s),
                 "p95_s": percentile_95(warm_s),
                 "real_time_factor": sum(warm_s) / audio_s if audio_s else None},
        "peak_ram_mib": ram, "peak_vram_mib": vram,
        "accuracy": {group: accuracy(found) for group, found in groups(rows).items()},
        "clips": rows,
    }


def versions(name: str) -> dict[str, str]:
    python = {"whisper": dictation.venv_python, "parakeet": parakeet.venv_python}[name]()
    code = ("import importlib.metadata as m, json, sys;"
            "print(json.dumps({p: m.version(p) for p in sys.argv[1:]}))")
    out = subprocess.run([str(python), "-I", "-c", code, *PACKAGES[name]], capture_output=True, text=True)
    return json.loads(out.stdout) if out.returncode == 0 else {}


def conditions() -> dict:
    cpu = re.search(r"model name\s*:\s*(.+)", Path("/proc/cpuinfo").read_text())
    gpu = None
    if dictation.has_nvidia():
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version,memory.total,memory.free",
                              "--format=csv,noheader"], capture_output=True, text=True).stdout
        found = out.split("\n")[0].split(", ")
        if len(found) == 4:
            gpu = "{}, driver {}, {} in all, {} free at the start".format(*found)
    return {"date": datetime.now().astimezone().replace(microsecond=0).isoformat(),
            "cpu": cpu[1] if cpu else platform.processor(), "threads": os.cpu_count(),
            "gpu": gpu,
            "kernel": platform.release(), "niceness": os.nice(0),
            "load_average_at_start": round(os.getloadavg()[0], 1)}


# ── Report ─────────────────────────────────────────────────────────────────

def _number(value: float | None, unit: str = "", digits: int = 2) -> str:
    return "not measured" if value is None else f"{value:.{digits}f}{unit}"


def _table(head: list[str], rows: list[list[str]]) -> list[str]:
    return ["| " + " | ".join(line) + " |" for line in (head, ["---"] * len(head), *rows)]


def markdown(report: dict) -> str:
    runs, setup = report["engines"], report["conditions"]
    lines = ["# Dictation benchmark", "", f"{setup['date']} · {report['clips']} clips, "
             f"{report['audio_s'] / 60:.1f} min of audio", ""]
    if runs:
        lines += _table(["", *(f"{r['engine']} on {r['device']}" for r in runs)], [
            ["Model", *(r["model"] for r in runs)],
            ["Weights", *(r["quantization"] for r in runs)],
            ["Versions", *(", ".join(f"{k} {v}" for k, v in r["versions"].items()) or "unknown"
                           for r in runs)],
            ["Hotwords", *(f"{r['hotwords']} {r['hotwords_result']}".strip() for r in runs)],
            ["Cold: load and transcribe, median", *(f"{_number(r['cold']['median_s'], ' s')} "
                                                    f"(n = {r['cold']['runs']})" for r in runs)],
            ["Warm: median", *(f"{_number(r['warm']['median_s'], ' s')} (n = {r['warm']['runs']})"
                               for r in runs)],
            [f"Warm: 95th percentile (from {P95_MIN_SAMPLES} runs)",
             *(_number(r["warm"]["p95_s"], " s") for r in runs)],
            ["Processing time ÷ audio time", *(_number(r["warm"]["real_time_factor"], "", 3) for r in runs)],
            ["Peak RAM of the worker", *(_number(r["peak_ram_mib"], " MiB", 0) for r in runs)],
            ["Peak GPU memory of the worker", *("none (CPU)" if r["device"] == "cpu" else
                                                _number(r["peak_vram_mib"], " MiB", 0) for r in runs)],
        ])
        lines += ["", "## Accuracy", ""]
        rows = [[group, f"{r['engine']} on {r['device']}", str(a["clips"]), str(a["words"]),
                 "not measured" if a["word_error_rate"] is None else f"{100 * a['word_error_rate']:.1f}%",
                 f"{a['terms_as_written']} of {a['terms']}" if a["terms"] else "no terms",
                 f"{a['terms_any_case']} of {a['terms']}" if a["terms"] else "no terms"]
                for group in dict.fromkeys(g for r in runs for g in r["accuracy"])
                for r in runs if (a := r["accuracy"].get(group))]
        lines += _table(["Clips", "Engine", "Count", "Words", "Word error rate", "Terms as written",
                         "Terms, any case"], rows)
    lines += ["", "## Conditions", ""]
    lines += [f"- {key.replace('_', ' ')}: {value}" for key, value in setup.items() if value is not None]
    lines += ["", "## Not measured", ""]
    lines += [f"- {item}" for item in report["not_measured"]] or ["- nothing was left out"]
    lines += ["", "Word error rate ignores case and punctuation and counts a number written another way "
              "as an error. These numbers hold for these clips and this machine only.", ""]
    return "\n".join(lines)


def gaps(samples: list[dict], missing: list[str], runs: list[dict], failed: dict[str, str]) -> list[str]:
    human = {s.get("language") for s in samples if s.get("voice") == "human"}
    found = [f"{name}: {reason}" for name, reason in failed.items()]
    found += [f"{audio}: no such recording" for audio in missing]
    found += [f"{label}: no clip with a human voice" for code, label in
              (("pt", "Portuguese"), ("en", "English"), ("mixed", "mixed Portuguese and English"))
              if code not in human]
    if not any(s.get("terms") for s in samples):
        found.append("technical terms: no clip lists any")
    for run in runs:
        if run["warm"]["p95_s"] is None:
            found.append(f"95th percentile of {run['engine']}: {run['warm']['runs']} runs, "
                         f"it needs {P95_MIN_SAMPLES}")
        if run["device"] == "cuda" and run["peak_vram_mib"] is None:
            found.append(f"GPU memory of {run['engine']}: nvidia-smi did not report it")
    return found


# ── Command line ───────────────────────────────────────────────────────────

def read_manifest(path: Path) -> tuple[list[dict], list[str]]:
    """The samples whose audio is there, and the names of the others."""
    samples = json.loads(path.read_text())["samples"]
    there = [s for s in samples if (path.parent / s["audio"]).is_file()]
    return there, [s["audio"] for s in samples if s not in there]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--engines", default=",".join(ENGINES))
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument("--model", default=config.Dictation.model, help="Whisper model on the GPU")
    parser.add_argument("--cpu-model", default=config.Dictation.cpu_model, help="Whisper model on the CPU")
    parser.add_argument("--parakeet-dir", default="", help="an existing model folder, only read")
    parser.add_argument("--hotwords", action="store_true", help="give the engines the terms of the manifest")
    parser.add_argument("--cold", type=int, default=3, help="times each model is loaded")
    parser.add_argument("--repeat", type=int, default=1, help="warm runs of each clip")
    parser.add_argument("--limit", type=int, help="only the first clips")
    parser.add_argument("--out", type=Path, default=Path("benchmark"))
    args = parser.parse_args(argv)
    args.engines = [name.strip() for name in args.engines.split(",") if name.strip()]
    if unknown := set(args.engines) - set(ENGINES):
        parser.error(f"unknown engine {', '.join(sorted(unknown))} (known: {', '.join(ENGINES)})")
    if args.cold < 0 or args.repeat < 1:
        parser.error("--cold must be 0 or more and --repeat 1 or more")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    os.environ["HF_HUB_OFFLINE"] = "1"  # a Whisper model that is not here is not fetched for this
    samples, missing = read_manifest(args.manifest)
    samples = samples[:args.limit]
    if not samples:
        print(f"no recordings beside {args.manifest}: record its texts first", file=sys.stderr)
        return 1
    terms = tuple(dict.fromkeys(t for s in samples for t in s.get("terms", []))) if args.hotwords else ()
    setup, runs, failed = conditions(), [], {}
    for name in args.engines:
        settings = config.Dictation(engine=name, device=args.device, model=args.model,
                                    cpu_model=args.cpu_model, parakeet_dir=args.parakeet_dir)
        if name == "whisper" and not dictation.installed():
            failed[name] = "not installed"
            continue
        print(f"{name}: {len(samples)} clips…", file=sys.stderr, flush=True)
        try:
            runs.append(measure(name, samples, args.manifest.parent, settings, terms, args.cold, args.repeat))
        except (dictation.DictationError, WrongEngine) as err:
            failed[name] = str(err)
    report = {"conditions": setup, "clips": len(samples),
              "audio_s": sum(c["audio_s"] for c in runs[0]["clips"]) if runs else 0.0,
              "options": {k: v for k, v in vars(args).items() if k not in ("manifest", "out")},
              "engines": runs, "not_measured": gaps(samples, missing, runs, failed)}
    args.out.mkdir(parents=True, exist_ok=True)
    text = markdown(report)
    (args.out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n")
    (args.out / "report.md").write_text(text)
    print(text)
    return 0 if runs else 1


if __name__ == "__main__":
    sys.exit(main())

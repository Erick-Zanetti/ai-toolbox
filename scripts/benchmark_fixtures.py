"""Download a few openly licensed speech clips for scripts/benchmark_stt.py.

  python3 scripts/benchmark_fixtures.py <folder> [--count 25]

Takes the first clips of the FLEURS test split (Google, CC-BY-4.0,
https://huggingface.co/datasets/google/fleurs) in Brazilian Portuguese and US
English, and writes <folder>/manifest.json with their reference texts. The
archives are read as a stream and dropped after the last clip needed. Nothing
is uploaded."""

from __future__ import annotations

import argparse
import array
import csv
import io
import json
import struct
import tarfile
import urllib.request
import wave
from pathlib import Path

# A fixed revision: the same clips every time.
REVISION = "70bb2e84b976b7e960aa89f1c648e09c59f894dd"
BASE = f"https://huggingface.co/datasets/google/fleurs/resolve/{REVISION}/data"
CONFIGS = {"pt_br": "pt", "en_us": "en"}
LICENSE = "FLEURS (Google), CC-BY-4.0, https://huggingface.co/datasets/google/fleurs"


def references(config: str) -> dict[str, str]:
    """File name → raw transcription (with punctuation and capitals)."""
    with urllib.request.urlopen(f"{BASE}/{config}/test.tsv", timeout=30) as r:
        rows = csv.reader(io.TextIOWrapper(r, "utf-8"), delimiter="\t", quoting=csv.QUOTE_NONE)
        return {row[1]: row[2] for row in rows if len(row) > 2}


def to_pcm16(data: bytes) -> tuple[int, bytes]:
    """Sample rate and 16-bit samples of a mono 32-bit float WAV, which is how
    FLEURS ships and what the `wave` module cannot read."""
    rate, samples, at = 0, b"", 12
    while at + 8 <= len(data):
        name, size = data[at:at + 4], struct.unpack("<I", data[at + 4:at + 8])[0]
        body = data[at + 8:at + 8 + size]
        if name == b"fmt ":
            kind, channels, rate = struct.unpack("<HHI", body[:8])
            if (kind, channels) != (3, 1):
                raise ValueError(f"expected mono float audio, got format {kind}, {channels} channels")
        elif name == b"data":
            samples = body
        at += 8 + size + size % 2
    floats = array.array("f", samples[:len(samples) - len(samples) % 4])
    return rate, array.array("h", (int(max(-1.0, min(1.0, x)) * 32767) for x in floats)).tobytes()


def save(data: bytes, target: Path) -> None:
    rate, samples = to_pcm16(data)
    with wave.open(str(target), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(samples)


def clips(config: str, count: int, folder: Path) -> list[dict]:
    texts, found = references(config), []
    url = f"{BASE}/{config}/audio/test.tar.gz"
    with urllib.request.urlopen(url, timeout=30) as response, \
            tarfile.open(fileobj=response, mode="r|gz") as archive:
        for member in archive:
            name = Path(member.name).name
            if not member.isfile() or name not in texts:
                continue
            target = folder / f"{CONFIGS[config]}-{len(found) + 1:02d}.wav"
            save(archive.extractfile(member).read(), target)
            found.append({"audio": target.name, "text": texts[name], "language": CONFIGS[config],
                          "voice": "human", "source": f"{LICENSE} ({config}/test/{name})"})
            if len(found) == count:
                break
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--count", type=int, default=25, help="clips per language")
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    samples = [clip for config in CONFIGS for clip in clips(config, args.count, args.folder)]
    manifest = args.folder / "manifest.json"
    manifest.write_text(json.dumps({"samples": samples}, ensure_ascii=False, indent=1) + "\n")
    print(f"{len(samples)} clips, {manifest}")


if __name__ == "__main__":
    main()

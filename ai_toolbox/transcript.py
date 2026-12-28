"""What a speech engine hands back, the same for every engine."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str = ""  # "" when the engine does not say
    engine: str = "whisper"  # the one that ran, not the one asked for
    model: str = ""
    device: str = ""  # cuda | cpu, the one that ran
    audio_s: float = 0.0
    load_s: float = 0.0  # loading the model for this dictation; 0 when it was in memory
    transcribe_s: float = 0.0
    # What became of the hotwords: "" (all used, or none given), "unsupported"
    # (the engine ignored them) or "shortened" (only the first ones fit).
    hotwords: str = ""

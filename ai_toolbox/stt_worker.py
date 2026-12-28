"""Speech-to-text worker. Runs inside the venv of its engine (faster-whisper or
sherpa-onnx), not the app's Python, and keeps the model loaded between requests.

  python stt_worker.py <model> <device> <compute_type> [whisper | parakeet]

For Parakeet <model> is the folder of the model, and <compute_type> is "int8" or
"int8+hotwords": hotwords need a slower search, chosen when the model loads.

Protocol, one JSON object per line:
  stdout first line: {"ready": true, "device": "..."} or {"error": "..."}
  stdin  request:    {"wav": "/path.wav", "language": "pt" | null, "hotwords": ["..."]}
                     (hotwords is optional)
  stdout response:   {"text": "...", "language": "pt", "transcribe_s": 0.61, "hotwords": ""}
                     or {"error": "..."}
  hotwords in the response: "" (used, or none given), "unsupported" (ignored) or
  "shortened" (the last ones did not fit). language is "" when the engine does not say.

It ends when stdin closes, so it does not outlive the app. It runs isolated and
cannot import the modules beside it: keep it in one file.
"""

import inspect
import json
import os
import sys
import time
import wave

SAMPLE_RATE = 16000
WHISPER_HOTWORD_TOKENS = 223  # faster-whisper drops what goes over, without a word
PARAKEET_THREADS = 4
PARAKEET_HOTWORDS_SCORE = 1.5
# Parakeet's memory grows with the square of the length, so long audio goes in pieces.
PIECE_MAX_S = 60
PIECE_MIN_S = 40
PAUSE_S = 0.2


def reply(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def read_wav(path: str):
    import numpy as np

    with wave.open(path) as w:
        frames = w.readframes(w.getnframes())
    return np.frombuffer(frames, np.int16).astype(np.float32) / 32768.0


# ── Whisper ────────────────────────────────────────────────────────────────

def _needs_download(err: Exception) -> bool:
    """The model is not on the disk, or its download was cut short."""
    return isinstance(err, FileNotFoundError) or "Unable to open file" in str(err)


def _whisper_model(name: str, device: str, compute: str):
    """From the disk when it is there: the library would ask the server every time."""
    from faster_whisper import WhisperModel

    try:
        return WhisperModel(name, device=device, compute_type=compute, local_files_only=True)
    except Exception as err:  # noqa: BLE001 - the library has no error of its own
        if not _needs_download(err):
            raise
    return WhisperModel(name, device=device, compute_type=compute)


def _fitting(terms: list, model) -> str:
    """The first hotwords, as many as Whisper has room for."""
    for count in range(len(terms), 0, -1):
        text = ", ".join(terms[:count])
        # Counted the way the library writes them into the prompt.
        if len(model.hf_tokenizer.encode(" " + text, add_special_tokens=False).ids) <= WHISPER_HOTWORD_TOKENS:
            return text
    return ""


def load_whisper(name: str, device: str, compute: str):
    model = _whisper_model(name, device, compute)
    takes_hotwords = "hotwords" in inspect.signature(model.transcribe).parameters

    def transcribe(samples, language, terms):
        options, outcome = {}, ""
        if terms and takes_hotwords:
            text = _fitting(terms, model)
            options = {"hotwords": text or None}
            outcome = "" if text == ", ".join(terms) else "shortened"
        elif terms:
            outcome = "unsupported"
        segments, info = model.transcribe(samples, beam_size=5, vad_filter=True, language=language, **options)
        return " ".join(s.text.strip() for s in segments).strip(), info.language, outcome

    return transcribe


# ── Parakeet ───────────────────────────────────────────────────────────────

def split(samples) -> list:
    """Pieces of at most a minute, cut in the quietest moment between 40 and 60 seconds."""
    import numpy as np

    pieces = []
    pause = int(PAUSE_S * SAMPLE_RATE)
    first, last = PIECE_MIN_S * SAMPLE_RATE, PIECE_MAX_S * SAMPLE_RATE
    while len(samples) > last:
        energy = np.cumsum(np.square(samples[first:last], dtype=np.float64))
        cut = first + int(np.argmin(energy[pause:] - energy[:-pause])) + pause // 2
        pieces.append(samples[:cut])
        samples = samples[cut:]
    return [*pieces, samples]


def _joined(terms: list) -> str:
    """The hotwords as sherpa-onnx takes them: "/" between terms, and a word that
    starts with ":", "#" or "@" would be read as a score."""
    words = ((word.lstrip(":#@") for word in term.replace("/", " ").split()) for term in terms)
    return "/".join(filter(None, (" ".join(filter(None, term)) for term in words)))


def load_parakeet(folder: str, _device: str, compute: str):
    import sherpa_onnx

    vocabulary = os.path.join(folder, "bpe.vocab")
    wide = compute.endswith("+hotwords") and os.path.exists(vocabulary)
    search = {"decoding_method": "modified_beam_search", "modeling_unit": "bpe", "bpe_vocab": vocabulary,
              "hotwords_score": PARAKEET_HOTWORDS_SCORE} if wide else {}
    recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
        **{part: os.path.join(folder, f"{part}.int8.onnx") for part in ("encoder", "decoder", "joiner")},
        tokens=os.path.join(folder, "tokens.txt"), model_type="nemo_transducer",
        num_threads=min(PARAKEET_THREADS, os.cpu_count() or 1), **search)

    def recognize(samples, hotwords: str) -> str:
        stream = recognizer.create_stream(hotwords) if hotwords else recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples)
        recognizer.decode_stream(stream)
        return stream.result.text.strip()

    def transcribe(samples, _language, terms):
        hotwords = _joined(terms) if wide else ""
        texts = [recognize(piece, hotwords) for piece in split(samples)] if len(samples) else []
        return " ".join(filter(None, texts)), "", "unsupported" if terms and not hotwords else ""

    return transcribe


# ── The loop ───────────────────────────────────────────────────────────────

LOADERS = {"whisper": load_whisper, "parakeet": load_parakeet}


def answer(transcribe, request: dict) -> dict:
    samples = read_wav(request["wav"])
    started = time.perf_counter()
    text, language, hotwords = transcribe(samples, request.get("language") or None,
                                          request.get("hotwords") or [])
    return {"text": text, "language": language, "transcribe_s": round(time.perf_counter() - started, 3),
            "hotwords": hotwords}


def main() -> None:
    model, device, compute = sys.argv[1:4]
    engine = sys.argv[4] if len(sys.argv) > 4 else "whisper"
    try:
        transcribe = LOADERS[engine](model, device, compute)
    except Exception as err:  # noqa: BLE001 - report any load failure to the app
        reply({"error": f"{type(err).__name__}: {err}"})
        return
    reply({"ready": True, "device": "cpu" if engine == "parakeet" else device})  # Parakeet has no GPU here

    for line in sys.stdin:
        try:
            result = answer(transcribe, json.loads(line))
        except Exception as err:  # noqa: BLE001
            result = {"error": f"{type(err).__name__}: {err}"}
        reply(result)


if __name__ == "__main__":
    main()

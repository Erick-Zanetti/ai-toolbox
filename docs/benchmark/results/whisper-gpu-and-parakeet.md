# Dictation benchmark

2026-12-28T09:03:22-03:00 · 50 clips, 8.4 min of audio

|  | whisper on cuda | parakeet on cpu |
| --- | --- | --- |
| Model | large-v3-turbo | parakeet-tdt-0.6b-v3-int8 |
| Weights | int8_float16 | int8 |
| Versions | faster-whisper 1.2.1, ctranslate2 4.8.3 | sherpa-onnx 2.0.4 |
| Hotwords | 0 | 0 |
| Cold: load and transcribe, median | 4.96 s (n = 3) | 2.83 s (n = 3) |
| Warm: median | 0.46 s (n = 50) | 0.45 s (n = 50) |
| Warm: 95th percentile (from 20 runs) | 0.61 s | 0.88 s |
| Processing time ÷ audio time | 0.047 | 0.045 |
| Peak RAM of the worker | 1814 MiB | 1493 MiB |
| Peak GPU memory of the worker | 1234 MiB | none (CPU) |

## Accuracy

| Clips | Engine | Count | Words | Word error rate | Terms as written | Terms, any case |
| --- | --- | --- | --- | --- | --- | --- |
| pt, human voice | whisper on cuda | 20 | 548 | 4.4% | no terms | no terms |
| pt, human voice | parakeet on cpu | 20 | 548 | 5.5% | no terms | no terms |
| en, human voice | whisper on cuda | 20 | 440 | 6.1% | no terms | no terms |
| en, human voice | parakeet on cpu | 20 | 440 | 4.3% | no terms | no terms |
| mixed, synthetic voice | whisper on cuda | 10 | 134 | 14.9% | 11 of 20 | 11 of 20 |
| mixed, synthetic voice | parakeet on cpu | 10 | 134 | 15.7% | 11 of 20 | 11 of 20 |

## Conditions

- date: 2026-12-28T09:03:22-03:00
- cpu: 12th Gen Intel(R) Core(TM) i7-12700K
- threads: 20
- gpu: NVIDIA GeForce RTX 3070 Ti, driver 620.85.02, 8192 MiB in all, 3660 MiB free at the start
- kernel: 6.18.68-2-lts
- niceness: 19
- load average at start: 16.9

## Not measured

- mixed Portuguese and English: no clip with a human voice

Word error rate ignores case and punctuation and counts a number written another way as an error. These numbers hold for these clips and this machine only.

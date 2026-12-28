# Dictation benchmark

2026-12-28T09:04:36-03:00 · 50 clips, 8.4 min of audio

|  | whisper on cuda | parakeet on cpu |
| --- | --- | --- |
| Model | large-v3-turbo | parakeet-tdt-0.6b-v3-int8 |
| Weights | int8_float16 | int8 |
| Versions | faster-whisper 1.2.1, ctranslate2 4.8.3 | sherpa-onnx 2.0.4 |
| Hotwords | 20 | 20 |
| Cold: load and transcribe, median | not measured (n = 0) | not measured (n = 0) |
| Warm: median | 0.45 s (n = 50) | 0.63 s (n = 50) |
| Warm: 95th percentile (from 20 runs) | 0.54 s | 1.19 s |
| Processing time ÷ audio time | 0.046 | 0.064 |
| Peak RAM of the worker | 1815 MiB | 1518 MiB |
| Peak GPU memory of the worker | 1234 MiB | none (CPU) |

## Accuracy

| Clips | Engine | Count | Words | Word error rate | Terms as written | Terms, any case |
| --- | --- | --- | --- | --- | --- | --- |
| pt, human voice | whisper on cuda | 20 | 548 | 4.4% | no terms | no terms |
| pt, human voice | parakeet on cpu | 20 | 548 | 5.3% | no terms | no terms |
| en, human voice | whisper on cuda | 20 | 440 | 5.0% | no terms | no terms |
| en, human voice | parakeet on cpu | 20 | 440 | 4.3% | no terms | no terms |
| mixed, synthetic voice | whisper on cuda | 10 | 134 | 6.0% | 17 of 20 | 17 of 20 |
| mixed, synthetic voice | parakeet on cpu | 10 | 134 | 14.9% | 12 of 20 | 12 of 20 |

## Conditions

- date: 2026-12-28T09:04:36-03:00
- cpu: 12th Gen Intel(R) Core(TM) i7-12700K
- threads: 20
- gpu: NVIDIA GeForce RTX 3070 Ti, driver 620.85.02, 8192 MiB in all, 3662 MiB free at the start
- kernel: 6.18.68-2-lts
- niceness: 19
- load average at start: 20.1

## Not measured

- mixed Portuguese and English: no clip with a human voice

Word error rate ignores case and punctuation and counts a number written another way as an error. These numbers hold for these clips and this machine only.

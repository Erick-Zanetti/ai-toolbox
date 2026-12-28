# Dictation benchmark

2026-12-28T09:05:40-03:00 · 50 clips, 8.4 min of audio

|  | whisper on cpu |
| --- | --- |
| Model | small |
| Weights | int8 |
| Versions | faster-whisper 1.2.1, ctranslate2 4.8.3 |
| Hotwords | 0 |
| Cold: load and transcribe, median | 5.39 s (n = 1) |
| Warm: median | 3.64 s (n = 50) |
| Warm: 95th percentile (from 20 runs) | 5.22 s |
| Processing time ÷ audio time | 0.380 |
| Peak RAM of the worker | 976 MiB |
| Peak GPU memory of the worker | none (CPU) |

## Accuracy

| Clips | Engine | Count | Words | Word error rate | Terms as written | Terms, any case |
| --- | --- | --- | --- | --- | --- | --- |
| pt, human voice | whisper on cpu | 20 | 548 | 7.1% | no terms | no terms |
| en, human voice | whisper on cpu | 20 | 440 | 6.8% | no terms | no terms |
| mixed, synthetic voice | whisper on cpu | 10 | 134 | 23.1% | 7 of 20 | 8 of 20 |

## Conditions

- date: 2026-12-28T09:05:40-03:00
- cpu: 12th Gen Intel(R) Core(TM) i7-12700K
- threads: 20
- gpu: NVIDIA GeForce RTX 3070 Ti, driver 620.85.02, 8192 MiB in all, 3660 MiB free at the start
- kernel: 6.18.68-2-lts
- niceness: 19
- load average at start: 26.1

## Not measured

- mixed Portuguese and English: no clip with a human voice

Word error rate ignores case and punctuation and counts a number written another way as an error. These numbers hold for these clips and this machine only.

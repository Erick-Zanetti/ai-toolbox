# Comparing the dictation engines

`scripts/benchmark_stt.py` runs Whisper and Parakeet on the same recordings,
through the same code the dictation uses, and writes `report.md` and
`report.json`. It records nothing, installs nothing and sends nothing anywhere.

## 1. Get recordings

**Your own voice** is the only thing that tells which engine suits you. The 22
phrases of [`manifest.json`](manifest.json) cover Brazilian Portuguese, English
and Portuguese mixed with development terms:

```sh
mkdir -p ~/stt-benchmark && cp docs/benchmark/manifest.json ~/stt-benchmark/
cd ~/stt-benchmark
pw-record --rate 16000 --channels 1 --format s16 pt-01.wav   # read the text, Ctrl+C
```

Repeat for each `audio` name. A phrase without a recording is listed in the
report as not measured. Speak as you normally dictate, with your usual
microphone. If you say it differently from the text, change the text.

**Public recordings** need no microphone. This takes the first 25 clips per
language of the FLEURS test set (people reading sentences, CC-BY-4.0):

```sh
python3 scripts/benchmark_fixtures.py ~/stt-benchmark-fleurs
```

They have no technical terms and no mixed speech.

## 2. Run

```sh
ai-toolbox engine                      # what is installed
python3 scripts/benchmark_stt.py ~/stt-benchmark/manifest.json --out ~/stt-benchmark/plain
python3 scripts/benchmark_stt.py ~/stt-benchmark/manifest.json --hotwords --out ~/stt-benchmark/hotwords
```

The second run gives the engines the `terms` of the manifest as hotwords.
`--device cpu` measures Whisper without the GPU, `--engines parakeet` runs one
engine alone, `--repeat 3` adds warm runs, `--help` has the rest.

Close games and other heavy programs first, and compare only runs made in the
same conditions: the report writes down the load, the free GPU memory and the
versions.

## 3. Read the report

| Line | Meaning |
|---|---|
| Cold | from nothing in memory to the text: what the first dictation waits for, less what it loads while you speak |
| Warm | from the end of the recording to the text, model in memory. The 95th percentile needs 20 runs |
| Processing time ÷ audio time | below 1 is faster than speech |
| Peak RAM, peak GPU memory | of the engine's own process |
| Word error rate | words wrong, missing or extra, over the words of the reference. Case and punctuation do not count; "25" for "twenty five" does |
| Terms as written / any case | technical terms that came out right, with and without the exact capitals |
| Not measured | what this run cannot tell you |

Clips are grouped by language and by voice. A synthetic voice (`"voice":
"synthetic"`) is kept apart: it says little about how a person is understood.

`report.json` keeps what each engine heard in every clip, so treat it like the
recordings if they are private.

## One run

2026-12-28, Core i7-12700K and RTX 3070 Ti, on a desktop in use (load average
17 to 26, lowest priority). 50 clips, 8.4 minutes: 20 Portuguese and 20 English
ones from FLEURS, and 10 of mixed speech read by a synthetic Brazilian voice
(Piper, faber). Full reports in [`results`](results).

| | Whisper large-v3-turbo, GPU | Whisper small, CPU | Parakeet, CPU |
|---|---|---|---|
| Cold, median | 4.96 s (n = 3) | 5.39 s (n = 1) | 2.83 s (n = 3) |
| Warm, median (n = 50) | 0.46 s | 3.64 s | 0.45 s |
| Warm, 95th percentile | 0.61 s | 5.22 s | 0.88 s |
| Processing ÷ audio | 0.047 | 0.380 | 0.045 |
| Peak RAM | 1814 MiB | 976 MiB | 1493 MiB |
| Peak GPU memory | 1234 MiB | none | none |
| Word error rate, Portuguese | 4.4% | 7.1% | 5.5% |
| Word error rate, English | 6.1% | 6.8% | 4.3% |
| Word error rate, mixed (synthetic) | 14.9% | 23.1% | 15.7% |
| Terms as written (synthetic) | 11 of 20 | 7 of 20 | 11 of 20 |

With the 20 terms as hotwords, on the same clips:

| | Whisper large-v3-turbo, GPU | Parakeet, CPU |
|---|---|---|
| Warm, median (n = 50) | 0.45 s | 0.63 s |
| Word error rate, Portuguese | 4.4% | 5.3% |
| Word error rate, English | 5.0% | 4.3% |
| Word error rate, mixed (synthetic) | 6.0% | 14.9% |
| Terms as written (synthetic) | 17 of 20 | 12 of 20 |

Not measured: a person speaking mixed Portuguese and English, spontaneous
speech, noisy rooms. With 20 clips per language, a difference of one or two
points between engines is within what other clips would change.

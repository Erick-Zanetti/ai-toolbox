# Proposal: meeting notes

Nothing here is implemented. It describes a separate feature that could reuse
the dictation engines: record a meeting when you ask for it, transcribe it on
your computer, and leave you with a Markdown file.

## What it does

1. You start it: `ai-toolbox meeting start`, or the palette. It never starts by
   itself, from a calendar, or when it detects a call.
2. It records two tracks, your microphone and the sound of the computer.
3. You pause, resume or stop it at any moment.
4. It transcribes locally, says who spoke, and opens the result for you to edit.
5. If you ask, one of your commands writes a summary and a list of tasks.
6. You export Markdown and delete the rest.

## Consent and visibility

- Before the first recording, a window says what is recorded and reminds you to
  tell the other people. Recording a call without consent is illegal in many
  places, and the app cannot know who agreed.
- While it records, a pill stays on screen on every workspace with a red dot,
  the elapsed time, both levels, Pause and Stop. There is no hidden mode: if the
  pill cannot be shown, the recording does not start.
- Paused means the recorder processes are stopped, not muted.

## Recording with PipeWire

- Microphone: `pw-record` on the default source, as dictation does.
- System: `pw-record -P '{ stream.capture.sink = true }'` on the default sink,
  which reads what is playing and needs no virtual device.
- Two mono 16 kHz files instead of one mix. Your own voice is then known without
  guessing, and echo from the loudspeakers can be told apart from other people.
- The files are written in five-minute pieces, so a crash loses minutes and not
  the meeting. An hour of both tracks takes about 230 MB.
- When the default device changes in the middle (headphones plugged in), the
  stream moves with it. The pill warns when a track has been silent for a minute.

## Who spoke

- The microphone track is "Me".
- The system track goes through a local diarizer. sherpa-onnx, which Parakeet
  already uses here, has one: a segmentation model (pyannote 3.0, MIT) and a
  speaker embedding model, about 30 MB together, on the CPU.
- It gives "Speaker 1", "Speaker 2". You rename them in the result. Voices are
  not stored or compared between meetings.
- Overlapping speech and similar voices are where diarizers fail. The result
  shows the time of each line, so you can check it.

## What it reuses

| Piece | Reused as it is | Needs work |
|---|---|---|
| `dictation.Engine`, `stt_worker.py` | loading, idle unload, engine choice, fallbacks, hotwords | a queue of pieces, and segment times in the answer |
| Parakeet | faster than real time on the CPU, no GPU memory | does not report the language |
| Whisper | language per piece, segment times | holds the GPU memory while it works |
| `history` | private files, atomic writes | meetings need their own folder and their own limit |
| `providers`, commands | the summary and the tasks | long text: split it, then join the parts |
| Hotwords | names of people and projects | a list per meeting |

Dictation keeps the priority: while you dictate, the meeting queue waits.

## Summary and tasks

Off by default. When you ask for them, the window names the provider that will
receive the transcript, every time, because a meeting holds other people's
words. With a local model (Ollama) nothing leaves the computer. Tasks come as a
Markdown checklist, with the time where each one was said.

## Files and deletion

- `~/.local/state/ai-toolbox/meetings/<date>/`: the audio pieces,
  `transcript.json` and `notes.md`, folder 0700, files 0600.
- The audio is deleted after the transcription, unless you keep it for that
  meeting.
- "Delete meeting" removes the folder. The dictation history and statistics
  never include meetings.
- Export writes one Markdown file where you choose: title, date, length,
  people, summary, tasks, transcript with times.

## Steps

1. Recorder: two tracks, pieces, pause, pill. Usable alone as a recorder.
2. Transcription queue on the existing engines, Markdown export, deletion.
3. Speakers.
4. Summary and tasks.

Each step is useful without the next one.

## Open questions

- How well the diarizer separates people in Portuguese calls: to be measured
  with recordings made for that purpose.
- Whether to transcribe during the meeting or after it. After is simpler and
  leaves the computer free during the call.
- Where the pill goes when the screen is being shared.

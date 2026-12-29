# Changelog

All notable changes to this project. Dates are YYYY-MM-DD.

## Unreleased

### Added
- Gemini models with your Google account, through the Antigravity CLI: provider
  type `gemini`. It runs without tools, and the conversation `agy` saves is
  deleted after each request, also when it fails or is cancelled.
- Hotwords: names and jargon the speech engine should expect
  (`hotwords` in `[dictation]`), optionally with the `glossary` terms.
- Snippets by voice (`[[dictation.snippets]]`): say a phrase, paste a saved text
  exactly as it is.
- A command per app (`[[dictation.apps]]`), chosen by the window you dictate
  into. The pill names the command and its provider; Tab picks another one.
- `ai-toolbox dictate --paste-last`, also in the palette: pastes the last
  dictation again, without recording or calling an AI.
- History: filter by source in the window and with `--source`, the kind of each
  dictation (as spoken, corrected, snippet, not corrected), Ctrl+Enter pastes.
- Dictation statistics (`ai-toolbox stats`, palette): words, speed, latency and
  time saved, for today, 7 days and in total. Local totals only, `[stats]` turns
  them off.
- NVIDIA Parakeet TDT 0.6B v3 as a second, optional speech engine that runs on
  the CPU (`engine = "parakeet"`), and `ai-toolbox engine` to install or remove it.
- Settings has a Dictation page, with a box to try it on made-up text.
- `scripts/benchmark_stt.py`: compares the engines on the same recordings.
- Reply (`ai-toolbox reply`, palette): writes your answer to the selected
  message from short notes in any language, in the message's language and
  your voice (`context.md`); empty notes suggest three replies. Copies, never
  replaces.
- Tone and alternatives in the result and reply windows: Ctrl+T cycles
  neutral → casual → formal → friendly → direct; Alt+Down lists three other
  versions to pick from.
- History of delivered results (last 50, `[history]` in config.toml, toggle
  in Settings): History in the palette, `ai-toolbox history [--json|--clear]`.
- Dictation: local Whisper speech-to-text (GPU or CPU), a recording pill,
  `ai-toolbox dictate [--then <command>]`, settings for model and language.
- Daemon mode: `ai-toolbox daemon` (and `ai-toolbox.service`) keeps one
  instance running; later calls reach it through a gdbus fast path, so
  windows open almost instantly.
- "Ask for a change" field in the result window (Ctrl+L): free instructions
  like "more formal" or "as bullet points" rework the current result.
- Personal dictionary (`glossary`): terms no command or translation changes.
- Commands: Make it professional, Make it casual, Shorten, Explain, Summarize.
- `{language}` placeholder and per-command `diff = false`.
- Pasting on GNOME and KDE through the RemoteDesktop portal (asks once).
- CI: lint and tests on GitHub Actions.
- AUR-ready `ai-toolbox-git` package (PKGBUILD + .SRCINFO, builds clean).

### Changed
- When the command after a dictation fails, the transcript is kept on the
  clipboard and in the history instead of being lost. Nothing is pasted.
- Esc, `--cancel` and closing the pill also stop a dictation that is already
  transcribing or running its command.
- The history keeps the last dictation even when newer results fill it.
- Settings writes `config.toml` atomically and keeps edits made to the file by
  hand while the window is open.
- Settings: every model field is now a list to pick from (provider default
  models, commands, translation, dictation), and so is Codex's reasoning
  effort. The lists come from the Claude CLI aliases, the Codex CLI's model
  cache, `agy models` and the OpenAI-compatible server's `/models` (both fetched
  in the background, Settings opens at once) and the Whisper sizes. A command's
  or translation's model list follows its provider; "Provider default" leaves
  the model unset.
- Dictation loads the speech model as soon as you start talking, and on the GPU
  uses 8-bit weights: large-v3-turbo takes about 1.2 GB there.
- Dictation uses the GPU only when 750 MiB stay free beside the model
  (`device = "auto"`); `device = "cuda"` skips this check.
- Dictation that falls back from the GPU to the CPU says so in a notification
  and in the journal.
- The daemon logs each action (name and command id, never your text) and any
  crash in a flow with its traceback; SIGUSR1 dumps all thread stacks.

### Fixed
- A CLI that leaves before reading the text is reported with its own error
  instead of "Broken pipe".
- When the window you dictated into closed meanwhile, the paste could land in
  another one (Sway, niri, and Hyprland's fallback). The text now stays on the
  clipboard.
- A speech worker that died left the dictation without an answer: it is started
  again and the recording is not lost.
- An OpenAI-compatible server that stops in the middle of an answer is an error:
  half a text no longer passes for a finished one.
- `{context}` or `{clipboard}` inside the text you selected is left as you wrote
  it, instead of being filled in.
- Cancelling a request to an OpenAI-compatible server no longer waits for it.
- Choosing something in the palette (Settings, History, a command) sometimes
  did nothing: windows reported their outcome only when Python's garbage
  collector destroyed them. They now report it the moment they close.
- Changing the dictation settings no longer leaves the previous speech model
  loaded, holding its GPU memory until the daemon stops.
- An app that owns the selection but never sends it no longer freezes the
  daemon: reading the selection and the clipboard gives up after 2 s.
- Hyprland: results go into a layer surface that holds the keyboard (a chat in
  a bar, a launcher), not into the last window behind it; there the dictation
  pill says that only the shortcut stops it.

## 0.1.0 — 2026-10-15

First release.

- AI commands on the selected text through the Claude Code / Codex CLIs
  (your subscriptions) or OpenAI-compatible servers (Ollama, LM Studio).
- Result window: original and result side by side with a word diff, both
  editable; Ctrl+R reruns on the result; Ctrl+Enter replaces the selection.
- Commands can instead replace the selection directly, with notifications.
- Command palette, translator (literal or adapted to your `context.md`),
  settings window (commands, notifications, models, languages, context).
- Follows the system theme (libadwaita) and language (English, Portuguese).
- Hyprland, Sway and niri window tracking; wtype / ydotool paste fallback.
- Arch PKGBUILD, desktop entry and icon.

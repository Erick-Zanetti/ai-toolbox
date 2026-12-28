# Dictation

Press the shortcut, talk, press it again: the text appears where you were.
Everything below is optional, and with none of it dictation works offline once
the speech model is installed.

- [Hotwords](#hotwords)
- [Snippets](#snippets)
- [Paste the last dictation again](#paste-the-last-dictation-again)
- [History](#history)
- [A command per app](#a-command-per-app)
- [Statistics](#statistics)
- [Whisper or Parakeet](#whisper-or-parakeet)
- [What leaves your computer](#what-leaves-your-computer)
- [Going back](#going-back)

Each setting is in Settings → Dictation and in `~/.config/ai-toolbox/config.toml`.
The file is read on every call, so an edit applies to the next dictation.

## What happens to what you say

1. The engine turns the recording into text, on your computer.
2. If all of it is the trigger of a [snippet](#snippets), the snippet is pasted
   exactly as saved. No command runs, not even one given with `--then`.
3. Otherwise at most one command runs on it. The first of these decides:
   1. `--then <command>` on the command line (`--then ''` means none);
   2. the first enabled [app rule](#a-command-per-app) that matches the window;
   3. `then` in `[dictation]`;
   4. nothing: the text is pasted as spoken.
4. The result goes into the window that had the focus when you started. Enter is
   never pressed for you.

While you talk, the pill shows the command that will run and its provider. Tab
and Shift+Tab pick another one, or none, for this dictation only. Enter stops,
Esc cancels, also while it is transcribing.

If the command fails, nothing is pasted: the notification says why, and the
transcript is on the clipboard and in the history. No other provider is tried.

## Hotwords

Names and jargon the engine should expect to hear:

```toml
[dictation]
hotwords = ["Hyprland", "DankMaterialShell", "Coucou", "Codex", "Solr", "Kubernetes"]
hotwords_from_glossary = false   # true: also use the terms of `glossary`
```

They are hints: the engine may still write something else, and nothing is
replaced afterwards. Blanks and repeats are dropped; the limits are 100 terms of
60 characters. Whisper takes 223 tokens of them, about 60 to 100 terms, and
leaves out the last ones. `glossary` is a different list, for the AI commands,
and keeps working as before.

- **Try**: dictate "abri o Hyprland" with and without the term.
- **Turn off**: `hotwords_enabled = false`, or empty the list.
- **Support**: Whisper, and Parakeet when its folder has `bpe.vocab` (the copy
  that AI Toolbox downloads has it). They help Whisper much more: in
  [our run](benchmark/README.md#one-run), 11 to 17 of 20 terms right, against 11
  to 12 with Parakeet. Settings and `ai-toolbox engine` say when the engine
  ignores them.

## Snippets

Say a phrase, get a saved text:

```toml
[[dictation.snippets]]
trigger = "prompt revisar código"
text = """
Review the change below.

- [ ] Does it do what the description says?
- [ ] Are the edge cases tested?
- [ ] Is there a simpler way?
"""
```

The whole dictation has to be the trigger. Upper and lower case, spaces and
punctuation at the end do not matter; accents and commas inside do. "Faz o
prompt revisar código" is ordinary speech.

The text goes out literally: placeholders, templates and shell syntax in it are
not expanded, and a snippet never starts another one. A notification says which
snippet was used. In a terminal without bracketed paste, a line break in a
snippet runs the line, as with any paste.

- **Try**: Settings → Dictation → Try it, type the phrase, see the result.
- **Turn off**: `enabled = false` in the snippet, or delete it.

## Paste the last dictation again

`ai-toolbox dictate --paste-last`, or "Paste the last dictation" in the palette,
pastes the final text of your last dictation into the window you are in now. It
does not record, transcribe or call an AI, and adds nothing to the history. Other
commands and clipboard changes in between do not matter.

Hyprland (Lua config), as an example:

```lua
hl.bind("SUPER + ALT + V", hl.dsp.exec_cmd("ai-toolbox dictate --paste-last"))
```

It reads the history, so with the history off, cleared or without a dictation it
says so and pastes nothing. It cannot be combined with `--then` or `--cancel`,
and refuses while a dictation is running.

## History

```sh
ai-toolbox history --source dictate          # only dictations
ai-toolbox history --source dictate --json   # with "kind"
```

`kind` is `spoken`, `corrected`, `snippet` or `recovered` (the command failed and
this is the transcript). Entries from older versions have it empty. In the
window, pick Dictations beside the search; Enter copies, Ctrl+Enter pastes into
the window you came from.

`max_entries` counts everything together, but with 2 or more the last dictation
is always kept, so `--paste-last` can find it.

- **Turn off**: `enabled = false` in `[history]`. **Delete**: `ai-toolbox history --clear`.

## A command per app

```toml
[[dictation.apps]]
app = "Slack"
command = "tone-professional"

[[dictation.apps]]
app = "chrome-web.whatsapp.com*"   # WhatsApp installed as a Chrome app
command = "tone-casual"

[[dictation.apps]]
app = "thunderbird"
command = "improve-writing"

[[dictation.apps]]
app = "obsidian"                   # Markdown notes
command = "fix-spelling"

[[dictation.apps]]
app = "foot"                       # a terminal: as spoken, whatever `then` says
command = ""
```

`app` is compared with the whole app_id or class of the window, case aside; `*`
stands for any text. The rules are read in order and the first enabled match
decides. `command` is the name of a file in `commands/`, without `.toml`; `""`
means as spoken. See the name of a window:

| Desktop | Command |
|---|---|
| Hyprland | `hyprctl activewindow -j \| jq -r .class` |
| Sway | `swaymsg -t get_tree \| jq -r '.. \| select(.focused?) \| .app_id'` |
| niri | `niri msg -j focused-window \| jq -r .app_id` |

Turning on a rule whose command uses an outside provider asks first, with the
name of the provider and the model.

**What a rule cannot see.** Only the window has a name. Claude Code, Codex and
vim in the same terminal are all that terminal, and every site in a browser is
that browser: AI Toolbox does not read titles or content to guess. For those,
pick the command yourself: Tab on the pill, or a second shortcut with
`dictate --then <command>`. A site installed as an app has a class of its own.
On GNOME and KDE the window is not known, so no rule applies; nor does one apply
to layer surfaces such as launchers.

- **Try**: Settings → Dictation → Try it shows the command and provider for an
  app without sending anything.
- **Turn off**: `enabled = false` in the rule, or delete it.

## Statistics

Palette → Dictation statistics, or:

```sh
ai-toolbox stats            # today, last 7 days, total
ai-toolbox stats --json
ai-toolbox stats --reset    # zero; the history stays
```

```toml
[stats]
enabled = true
typing_wpm = 40   # your typing speed
```

- **Words** are what the engine heard, before snippets and commands.
- **Words per minute** = all the words ÷ all the recorded time of the period.
- **Time saved** = words ÷ `typing_wpm` − recorded time − transcription −
  commands. Never below zero. Loading the model is not in it, because most of it
  happens while you talk.
- Loading the model, transcribing and running a command are counted apart.
- Cancelled, empty and failed dictations are counted, without words. Pasting
  again counts nothing. Dictations from before this feature are not in it.

`~/.local/state/ai-toolbox/stats.json` holds daily totals of the last 7 days and
one total for the rest: numbers, languages, engine and command names. No text,
no audio, no window names.

## Whisper or Parakeet

```toml
[dictation]
engine = "whisper"   # or "parakeet"
```

| | Whisper (default) | Parakeet TDT 0.6B v3 |
|---|---|---|
| Runs on | NVIDIA GPU, or CPU with a smaller model | CPU (int8), 4 threads |
| Memory | 1.2 GB of GPU memory (large-v3-turbo), 1.8 GB of RAM | 1.5 GB of RAM, 2 GB with recordings over a minute |
| Languages | about 100, detected or fixed | 25 European ones, detected; it does not say which |
| Portuguese | | trained on European Portuguese, according to NVIDIA |
| Hotwords | yes | yes, with a slower search and less effect |
| Download | about 1 GB with the GPU libraries, on first use | 770 MB, only when you ask |
| Licence | MIT | runtime Apache-2.0, model CC-BY-4.0 (NVIDIA) |

Install Parakeet from Settings → Dictation, or:

```sh
ai-toolbox engine                     # what is installed
ai-toolbox engine install parakeet    # shows size, source and progress
ai-toolbox engine remove parakeet
```

It has its own environment and folder and does not touch Whisper's. Only the
chosen engine is loaded, and it leaves the memory after `idle_unload_minutes`.

If you already have the sherpa-onnx int8 export of this model, for example from
Coucou (`~/.local/share/coucou/Models/parakeet-tdt-0.6b-v3-int8`), point
`parakeet_dir` at it: AI Toolbox only reads it, and still needs the runtime from
`engine install`. Coucou's copy has no `bpe.vocab`, so hotwords do not work with
it.

When Parakeet cannot run, Whisper does the dictation if it is installed, and a
notification says why. When the GPU is short of memory, Whisper runs on the CPU
and says so; the first time, it downloads `cpu_model` if it is not there yet. No
fallback sends your voice or your text anywhere.

To choose with numbers instead of impressions, see
[Comparing the engines](benchmark/README.md).

- **Turn off**: `engine = "whisper"`.

## What leaves your computer

Nothing, unless a command runs. Then the transcript, never the audio, goes to
that command's provider: Claude or ChatGPT through their CLIs, or the server you
configured. Settings names the provider before a rule that uses one is enabled.
Installing an engine downloads it from PyPI and Hugging Face.

## Going back

To undo a feature, use its "Turn off" line above. To return to a version without
these settings, first delete from `config.toml` the ones you used, because
older versions refuse unknown keys in `[dictation]`:

- in `[dictation]`: `engine`, `parakeet_dir`, `hotwords`, `hotwords_enabled`,
  `hotwords_from_glossary`;
- every `[[dictation.snippets]]` and `[[dictation.apps]]` table.

`[stats]`, the history and the statistics file can stay: older versions ignore
them. `ai-toolbox engine remove parakeet` before that frees its 770 MB.

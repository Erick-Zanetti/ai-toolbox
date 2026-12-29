"""Load ~/.config/ai-toolbox: config.toml, context.md and commands/*.toml."""

from __future__ import annotations

import contextlib
import ipaddress
import os
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from . import hotwords, snippets, styles

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "ai-toolbox"
# Defaults shipped next to the code (checkout) or in /usr/share (packages).
EXAMPLES_DIRS = (
    Path(__file__).resolve().parent.parent / "examples",
    Path("/usr/share/ai-toolbox/examples"),
    Path("/usr/local/share/ai-toolbox/examples"),
)

OUTPUTS = ("replace", "window")
KINDS = ("claude", "codex", "gemini", "openai")
NOTIFICATIONS = ("all", "errors", "off")
ENGINES = ("whisper", "parakeet")
MAX_HISTORY = 1000
MAX_TYPING_WPM = 300


class ConfigError(Exception):
    pass


def _is_this_computer(url: str) -> bool:
    try:
        host = urlsplit(url).hostname or ""
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class Model:
    """Which account (provider) and model answers a request."""

    provider: str
    model: str
    reasoning: str | None = None
    kind: str = ""  # claude | codex | gemini | openai; defaults to the provider name
    base_url: str | None = None  # openai: e.g. http://localhost:11434/v1 (Ollama)
    api_key_env: str | None = None  # openai: env var holding the key, if any

    @property
    def type(self) -> str:
        return self.kind or self.provider

    @property
    def external(self) -> bool:
        """Whether the text leaves this computer."""
        return self.type != "openai" or not _is_this_computer(self.base_url or "")


@dataclass(frozen=True)
class Command:
    id: str
    name: str
    icon: str
    prompt: str
    output: str
    model: Model
    diff: bool = True  # highlight changes in the result window

    @property
    def label(self) -> str:
        """What it is and who answers, for where somebody picks one."""
        return f"{self.name} · {self.model.provider}"


@dataclass(frozen=True)
class Translate:
    languages: tuple[str, ...]
    pair: tuple[str, str]
    literal: Model
    contextual: Model


@dataclass(frozen=True)
class Dictation:
    engine: str = "whisper"  # whisper | parakeet
    model: str = "large-v3-turbo"  # whisper on the GPU
    cpu_model: str = "small"  # whisper without a usable NVIDIA GPU
    device: str = "auto"  # auto | cuda | cpu
    language: str = ""  # "" = detect; or "pt", "en"...
    then: str = ""  # command applied to the transcript before pasting
    idle_unload_minutes: int = 10  # free the memory when unused
    parakeet_dir: str = ""  # an existing sherpa-onnx model folder, only read; "" = the one we download
    hotwords: tuple[str, ...] = ()  # names the engine should expect to hear
    hotwords_enabled: bool = True
    hotwords_from_glossary: bool = False  # add the glossary terms to the hotwords
    snippets: tuple[snippets.Snippet, ...] = ()
    apps: tuple[styles.AppRule, ...] = ()  # a command per window, the first match wins


@dataclass(frozen=True)
class History:
    enabled: bool = True  # keep the last delivered results
    max_entries: int = 50


@dataclass(frozen=True)
class Stats:
    enabled: bool = True  # daily totals of the dictations: numbers, never text
    typing_wpm: int = 40  # your typing speed, for the time saved


@dataclass(frozen=True)
class Config:
    default: Model
    translate: Translate
    context: str
    terminal_classes: tuple[str, ...]
    copy_fallback: bool = False
    notifications: str = "all"  # all | errors | off
    glossary: tuple[str, ...] = ()  # terms the AI must never change
    dictation: Dictation = Dictation()
    history: History = History()
    stats: Stats = Stats()
    commands: dict[str, Command] = field(default_factory=dict)


def read_toml(path: Path) -> dict:
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except ValueError as err:  # not TOML, or not even text
        raise ConfigError(f"{path}: {err}") from err


def _table(raw: dict, name: str) -> dict:
    table = raw.get(name, {})
    if not isinstance(table, dict):
        raise ConfigError(f"[{name}] must be a table")
    return table


def _model(raw: dict, fallback: Model, providers: dict) -> Model:
    provider = raw.get("provider", fallback.provider)
    if provider not in providers:
        raise ConfigError(f"unknown provider '{provider}' (known: {', '.join(providers)})")
    defaults = providers[provider]
    same_provider = provider == fallback.provider
    model = raw.get("model") or (fallback.model if same_provider else "") or defaults.get("model")
    if not model:
        raise ConfigError(f"provider '{provider}' needs a model")
    kind = defaults.get("type", provider)
    if kind not in KINDS:
        raise ConfigError(f"provider '{provider}': type must be one of {KINDS}")
    if kind == "openai" and not defaults.get("base_url"):
        raise ConfigError(f"provider '{provider}': type 'openai' needs base_url")
    return Model(
        provider=provider,
        model=model,
        reasoning=raw.get("reasoning", defaults.get("reasoning")),
        kind=kind if kind != provider else "",
        base_url=defaults.get("base_url"),
        api_key_env=defaults.get("api_key_env"),
    )


def _command(path: Path, raw: dict, default: Model, providers: dict) -> Command:
    if "prompt" not in raw:
        raise ConfigError(f"{path}: missing 'prompt'")
    output = raw.get("output", "window")
    if output not in OUTPUTS:
        raise ConfigError(f"{path}: output must be one of {OUTPUTS}")
    return Command(
        id=path.stem,
        name=raw.get("name", path.stem),
        icon=raw.get("icon", "document-edit-symbolic"),
        prompt=raw["prompt"],
        output=output,
        model=_model(raw, default, providers),
        diff=bool(raw.get("diff", True)),
    )


def _default(raw: dict) -> Model:
    providers = raw.get("providers", {})
    if not providers:
        raise ConfigError("config.toml: no [providers]")
    name = raw.get("default_provider", next(iter(providers)))
    return _model({"provider": name}, Model(name, ""), providers)


def resolve(raw: dict, commands: dict[str, dict]) -> dict[str, Command]:
    """`commands` as they are being edited, each with the model that answers it. The
    ones that would not load are left out."""
    found = {}
    with contextlib.suppress(ConfigError):
        default = _default(raw)
        for command_id, table in commands.items():
            with contextlib.suppress(ConfigError):
                found[command_id] = _command(Path(f"{command_id}.toml"), table, default, raw["providers"])
    return found


def ensure_user_config(config_dir: Path = CONFIG_DIR) -> None:
    """First run: copy the shipped examples so the user has files to edit."""
    if (config_dir / "config.toml").exists():
        return
    source = next((d for d in EXAMPLES_DIRS if (d / "config.toml").exists()), None)
    if source is None:
        raise ConfigError(f"no {config_dir / 'config.toml'} and no shipped examples found")
    shutil.copytree(source, config_dir, dirs_exist_ok=True)


def dictation_settings(raw: dict) -> Dictation:
    """The [dictation] table."""
    known = {f for f in Dictation.__dataclass_fields__}
    unknown = set(raw) - known
    if unknown:
        raise ConfigError(f"[dictation]: unknown keys {sorted(unknown)}")
    for key in ("hotwords_enabled", "hotwords_from_glossary"):
        if not isinstance(raw.get(key, True), bool):
            raise ConfigError(f"dictation.{key} must be true or false")
    if not isinstance(raw.get("hotwords", []), list):
        raise ConfigError("dictation.hotwords must be a list")
    for key in ("engine", "model", "cpu_model", "device", "language", "then", "parakeet_dir"):
        if not isinstance(raw.get(key, ""), str):
            raise ConfigError(f"dictation.{key} must be text")
    minutes = raw.get("idle_unload_minutes", 1)
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes < 0:
        raise ConfigError("dictation.idle_unload_minutes must be a number of minutes")
    try:
        settings = Dictation(**{**raw,
                                "hotwords": hotwords.clean(raw.get("hotwords", [])),
                                "snippets": snippets.parse(raw.get("snippets", [])),
                                "apps": styles.parse(raw.get("apps", []))})
    except ValueError as err:
        raise ConfigError(f"[dictation]: {err}") from err
    if settings.device not in ("auto", "cuda", "cpu"):
        raise ConfigError("dictation.device must be auto, cuda or cpu")
    if settings.engine not in ENGINES:
        raise ConfigError(f"dictation.engine must be one of {ENGINES}")
    return settings


def _history(raw: dict) -> History:
    unknown = set(raw) - set(History.__dataclass_fields__)
    if unknown:
        raise ConfigError(f"[history]: unknown keys {sorted(unknown)}")
    settings = History(**raw)
    if not isinstance(settings.enabled, bool):
        raise ConfigError("history.enabled must be true or false")
    if (isinstance(settings.max_entries, bool) or not isinstance(settings.max_entries, int)
            or not 1 <= settings.max_entries <= MAX_HISTORY):
        raise ConfigError(f"history.max_entries must be a number from 1 to {MAX_HISTORY}")
    return settings


def stats_settings(raw: dict) -> Stats:
    """The [stats] table."""
    unknown = set(raw) - set(Stats.__dataclass_fields__)
    if unknown:
        raise ConfigError(f"[stats]: unknown keys {sorted(unknown)}")
    settings = Stats(**raw)
    if not isinstance(settings.enabled, bool):
        raise ConfigError("stats.enabled must be true or false")
    if (isinstance(settings.typing_wpm, bool) or not isinstance(settings.typing_wpm, int)
            or not 1 <= settings.typing_wpm <= MAX_TYPING_WPM):
        raise ConfigError(f"stats.typing_wpm must be a number from 1 to {MAX_TYPING_WPM}")
    return settings


def check(raw: dict) -> None:
    """ConfigError when the dictation, the history or the statistics cannot work with it."""
    dictation_settings(_table(raw, "dictation"))
    _history(_table(raw, "history"))
    stats_settings(_table(raw, "stats"))


def load(config_dir: Path = CONFIG_DIR) -> Config:
    if config_dir == CONFIG_DIR:
        ensure_user_config(config_dir)
    raw = read_toml(config_dir / "config.toml")
    default = _default(raw)
    providers = raw["providers"]

    notifications = raw.get("notifications", "all")
    if notifications not in NOTIFICATIONS:
        raise ConfigError(f"notifications must be one of {NOTIFICATIONS}")

    tr = raw.get("translate", {})
    pair = tuple(tr.get("pair", ("English", "Portuguese (Brazil)")))
    if len(pair) != 2:
        raise ConfigError("translate.pair needs exactly two languages")
    languages = tuple(dict.fromkeys([*pair, *tr.get("languages", [])]))
    translate = Translate(
        languages=languages,
        pair=pair,
        literal=_model(tr.get("literal", {}), default, providers),
        contextual=_model(tr.get("contextual", {}), default, providers),
    )

    context_file = config_dir / "context.md"
    context = context_file.read_text() if context_file.exists() else ""

    commands_dir = config_dir / "commands"
    commands = {
        cmd.id: cmd
        for cmd in (_command(p, read_toml(p), default, providers)
                    for p in sorted(commands_dir.glob("*.toml")))
    }

    return Config(
        default=default,
        translate=translate,
        context=context,
        terminal_classes=tuple(raw.get("terminal_classes", ())),
        copy_fallback=bool(raw.get("copy_fallback", False)),
        notifications=notifications,
        glossary=tuple(str(term) for term in raw.get("glossary", ()) if str(term).strip()),
        dictation=dictation_settings(_table(raw, "dictation")),
        history=_history(_table(raw, "history")),
        stats=stats_settings(_table(raw, "stats")),
        commands=commands,
    )

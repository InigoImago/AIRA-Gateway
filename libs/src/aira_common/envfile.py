"""The environment file: one grammar for writing it and for every process that reads it (`FRD-158`).

Two halves of one file format, kept in one module so that they cannot drift apart:

- **writing** — :func:`text`, each value by :func:`env_value`, used by
  `python -m aira_common.config render` and by `tools/config_render.py`;
- **reading** — :func:`parse` and :func:`load`, which every AIRA process runs before anything else
  when `AIRA_ENV_FILE` names a file (`aira_gateway/__init__.py`, `aira_management/__init__.py`,
  the healthcheck).

## Why the process loads it

Compose interpolates `${VAR}` in its own file before any container runs, so a file that one
container writes can never become another container's `environment:`. A process that reads the
file itself is the only way a rendered configuration reaches it without a rendered file on the
machine that runs Compose. It is still the environment: the file is loaded *into* `os.environ`,
and everything that reads the environment — the Vault loader, the settings classes, the
OpenTelemetry SDK, an HTTP client's CA bundle — reads it unchanged (`ADR-0057`).

## The environment the process was started with wins

A variable already present is kept, **even when it is empty**, because `AIRA_CORS_ORIGINS=` is an
answer. That lets a deployment name one value per service over the one the file holds for all of
them — Management's database — and keeps an image's statement of what it is (`AIRA_BUILD_VERSION`)
out of a file's reach. The names kept are listed, so a log line can say which.

## Refused rather than guessed

Only `render` writes this file. A line that is not `NAME=value`, a name set twice, a file that is
not UTF-8 or is larger than any rendered file can be: each is a file somebody else made, and a
process that guessed would run on a configuration nobody wrote. It does not start, and says why,
with the path (`ADR-0007`). No message quotes a value: the reason names a line, never its content.

Standard library only: the healthcheck imports this every fifteen seconds in every container.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable, Mapping, MutableMapping
from dataclasses import dataclass

#: The variable that names the file. Read from the environment the process was started with, never
#: from the file itself.
VARIABLE = "AIRA_ENV_FILE"

#: Larger than any rendered file can be — every setting both planes declare is a few kilobytes —
#: so a path that names something else (a log, a device) is refused instead of read.
LARGEST_BYTES = 1 << 20

#: What a variable's name may be, here and in the console's reader of the same file.
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

#: The stamp a rendered file carries: what it was rendered from, and the SHA-256 of that.
STAMP_SOURCE = "# aira-config-source:"
STAMP_DIGEST = "# aira-config-sha256:"

#: A value made only of these is written bare: Compose reads it back unchanged without quotes.
_BARE = re.compile(r"[A-Za-z0-9_./:@%+=-]+")
#: What a double-quoted value escapes, and how. `$` is doubled rather than backslashed because that
#: is Compose's own spelling of a literal dollar.
_DOUBLE_QUOTED_ESCAPES = {"\\": "\\\\", '"': '\\"', "$": "$$", "\n": "\\n", "\r": "\\r"}
#: The escapes a double-quoted value may carry when read back, and `$$`, Compose's literal `$`.
_DOUBLE_QUOTED_READ = re.compile(r"\\([\\\"nrt$])|\$\$")
_UNESCAPED = {"\\": "\\", '"': '"', "n": "\n", "r": "\r", "t": "\t", "$": "$"}


def env_value(value: str) -> str:
    """`value` as a line's right-hand side, such that Compose and :func:`read_env_value` read back
    exactly `value`.

    - **Bare** when it holds nothing Compose interprets.
    - **Single-quoted** otherwise: Compose reads a single-quoted value literally — no `$`
      interpolation, no backslash escapes — so `\\bACME-\\d{8}\\b` and `db$prod` arrive as written.
    - **Double-quoted with every escape spelled out** only for what a single-quoted value cannot
      hold: a `'`, a line break, and a trailing backslash (it would escape the closing quote).

    Never plain double quotes: inside them Compose interpolates `$` and unescapes `\\b`, so a
    redaction pattern's word boundary would arrive as a backspace and silently match nothing.
    """
    if _BARE.fullmatch(value):
        return value
    if "'" not in value and "\n" not in value and "\r" not in value and not value.endswith("\\"):
        return f"'{value}'"
    escaped = "".join(_DOUBLE_QUOTED_ESCAPES.get(character, character) for character in value)
    return f'"{escaped}"'


def read_env_value(raw: str) -> str:
    """The value a line's right-hand side carries, by the grammar :func:`env_value` writes.

    The reader and the writer are one grammar, and it is Compose's: a reader that merely stripped
    the quotes would agree with any writer, which is how a quoting defect passes its own test.
    """
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1].replace("\\'", "'")
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        return _DOUBLE_QUOTED_READ.sub(
            lambda match: _UNESCAPED[match.group(1)] if match.group(1) else "$", raw[1:-1]
        )
    return raw


class NotAnEnvFile(ValueError):
    """The text is not a file `render` wrote. The message names a line, never its content."""


def parse(text: str) -> dict[str, str]:
    """Every variable the text sets, in the order it sets them.

    **Split on line feeds and nothing else.** `str.splitlines` also splits on a form feed, a
    vertical tab and Unicode's line and paragraph separators, any of which a single-quoted value may
    hold as it is — and the value would arrive cut in two. A carriage return before the line feed
    is dropped, so a file that passed through an editor that writes them still reads.
    """
    out: dict[str, str] = {}
    first: dict[str, int] = {}
    for number, line in enumerate(text.split("\n"), start=1):
        line = line.removesuffix("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, separator, raw = line.partition("=")
        if not separator:
            raise NotAnEnvFile(f"line {number} is not NAME=value")
        if not NAME.fullmatch(name):
            raise NotAnEnvFile(f"line {number} does not begin with a variable's name")
        if name in first:
            raise NotAnEnvFile(f"{name} is set on line {first[name]} and again on line {number}")
        first[name] = number
        out[name] = read_env_value(raw)
    return out


def text(values: Mapping[str, str], header: Iterable[str] = ()) -> str:
    """The file: the header's comment lines as given, then one `NAME=value` line per variable,
    sorted, so the same values are always the same bytes — and the same SHA-256."""
    lines = list(header)
    for line in lines:
        if line and not line.startswith("#"):
            raise ValueError("a header line is a comment or empty")
    for name in sorted(values):
        if not NAME.fullmatch(name):
            raise ValueError(f"{name!r} is not a variable's name")
        lines.append(f"{name}={env_value(values[name])}")
    return "\n".join(lines) + "\n"


def sha256_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True, slots=True)
class Loaded:
    """What a process loaded: the file, its SHA-256 as read, every name it sets, and the names the
    process's own environment already held and kept."""

    path: str
    sha256: str
    names: tuple[str, ...]
    overridden: tuple[str, ...]


class EnvFileUnusable(SystemExit):
    """`AIRA_ENV_FILE` names a file this process cannot run on, so it does not start.

    A :class:`SystemExit`, so the process ends with the sentence and status 1 rather than a
    traceback through whatever import was running — the structured line before it says the same.
    """

    def __init__(self, path: str, reason: str) -> None:
        self.path = path
        self.reason = reason
        super().__init__(
            f"{VARIABLE} names {path}, and {reason}. The process does not start on its defaults "
            "instead."
        )


def load(environ: MutableMapping[str, str] | None = None) -> Loaded | None:
    """Load the file `AIRA_ENV_FILE` names into ``environ``; ``None`` when it names none.

    Raises :class:`EnvFileUnusable` for a file that is missing, unreadable, too large, not UTF-8 or
    not one `render` writes.
    """
    environ = os.environ if environ is None else environ
    named = environ.get(VARIABLE, "").strip()
    if not named:
        return None
    path = os.path.abspath(named)
    try:
        with open(path, "rb") as handle:
            raw = handle.read(LARGEST_BYTES + 1)
    except OSError as exc:
        raise EnvFileUnusable(
            path, f"it cannot be read ({exc.strerror or type(exc).__name__})"
        ) from None
    if len(raw) > LARGEST_BYTES:
        raise EnvFileUnusable(
            path, f"it is larger than {LARGEST_BYTES} bytes, which no rendered file is"
        )
    try:
        values = parse(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise EnvFileUnusable(path, f"it is not UTF-8 (byte {exc.start})") from None
    except NotAnEnvFile as exc:
        raise EnvFileUnusable(path, str(exc)) from None
    overridden = tuple(name for name in values if name in environ)
    for name, value in values.items():
        if name not in environ:
            environ[name] = value
    return Loaded(path=path, sha256=sha256_of(raw), names=tuple(values), overridden=overridden)


#: What this process loaded at its start — `None` before, and when no file was named.
_loaded: Loaded | None = None
_attempted = False


def load_at_start() -> Loaded | None:
    """Load the file once per process, before anything reads the environment.

    Called from the gateway's and Management's package `__init__`. A second call answers what the
    first loaded instead of loading again — on the second pass every name would read as kept from
    the environment, which it now is.
    """
    global _loaded, _attempted
    if _attempted:
        return _loaded
    _attempted = True
    try:
        _loaded = load()
    except EnvFileUnusable as exc:
        _say_unusable(exc)
        raise
    return _loaded


def loaded() -> Loaded | None:
    """What :func:`load_at_start` loaded, for the line a process writes when it has started."""
    return _loaded


def forget_for_tests() -> None:
    """Forget what was loaded, so the next :func:`load_at_start` loads again."""
    global _loaded, _attempted
    _loaded = None
    _attempted = False


def _say_unusable(exc: EnvFileUnusable) -> None:
    """One structured line before the process ends (`FRD-631`).

    The settings that configure logging may be in the very file that cannot be read, so the line is
    written as logging is configured by default — to the container's output, which is where
    somebody looks when a container does not start. Imported here, and only here, because the
    healthcheck imports this module and must not pay for structlog on its way to a heartbeat.
    """
    import structlog

    from aira_common.logging import configure_logging, get_logger

    if not structlog.is_configured():
        configure_logging()
    get_logger("aira_common.envfile").error(
        "env_file_unusable",
        category="lifecycle",
        env_file=exc.path,
        reason=exc.reason,
        hint=(
            f"{VARIABLE} names the file a deployment's `config` service renders; run it, or unset "
            f"{VARIABLE} to configure this process from its environment alone"
        ),
    )

"""The one-shot `config` service: an installation's YAML in, an environment file out (`FRD-158`).

    python -m aira_common.config render --to /run/aira/aira.env [--from FILE] [--check]
    python -m aira_common.config check [--from FILE]

**Where the YAML comes from**, the first that is set and not empty: ``--from`` (a mounted file),
then `AIRA_CONFIG_YAML_B64` (the file, base64 — a value with line breaks does not survive every
shell and CI server on its way to Compose), then `AIRA_CONFIG_YAML` (the file as text). Empty
counts as unset: an empty YAML renders nothing, and a file of nothing would start every service on
its defaults.

**What is written, and when.** `render` writes only a configuration that renders and — with
``--check``, and always for `check` — that every plane this image carries would start on. The text
is read back by the loader's own grammar before anything is written, then written to a temporary
file in the target's directory and renamed over it, mode ``0644``: it holds no secret, and the
console's nginx reads it as another user. Whatever fails, the previous file is the one in force,
and every service that restarts — after a reboot too — starts on the last configuration that passed.

**What is said.** Structured lines (`FRD-631`), never a value: the names of the variables, the
SHA-256 of the YAML as read and of the file as written, the key a refusal is about, and a finding's
sentence with every value replaced by its variable's name. Exit 0 written (or accepted), 1 a finding
the file owns, 2 nothing rendered — no YAML, a YAML that does not parse or is refused, or a file
that could not be written. Nothing is written on 1 or 2.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import contextlib
import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from aira_common.config import check as planes
from aira_common.config.installation import SOURCE_VARIABLES, ConfigError, parse_yaml, render
from aira_common.envfile import STAMP_DIGEST, STAMP_SOURCE, NotAnEnvFile, parse, sha256_of, text

#: Exit statuses, as `tools/config_check.py` has always used them.
ACCEPTED = 0
FINDING = 1
NOT_RENDERED = 2

#: The mode of the written file: every container that mounts it may read it, and none may change it.
MODE = 0o644

#: What this process calls itself in its lines (`process`).
PROCESS = "config"

#: Each plane as a sentence names it.
PLANE_NAMES = {"gateway": "the gateway", "management": "Management"}

#: What a refusal by `render` leaves behind.
UNCHANGED = "nothing was written: the previous file, if there is one, is the one in force"


@dataclass(frozen=True, slots=True)
class Source:
    """The YAML as read, and where from: a file's path or the variable that held it."""

    name: str
    raw: bytes

    @property
    def sha256(self) -> str:
        return sha256_of(self.raw)


def read_source(from_path: str | None, environ: Mapping[str, str]) -> tuple[Source, list[str]]:
    """The YAML, and the names of the other sources that were set and are not read.

    Raises :class:`ConfigError` when none is set, or the one that is cannot be read.
    """
    present = [name for name in SOURCE_VARIABLES if environ.get(name, "").strip()]
    if from_path:
        try:
            raw = Path(from_path).read_bytes()
        except OSError as exc:
            raise ConfigError(
                f"--from names {from_path}, which cannot be read ({exc.strerror})"
            ) from None
        return Source(from_path, raw), present
    if not present:
        raise ConfigError(
            "no configuration to render: --from names no file, and "
            + " and ".join(SOURCE_VARIABLES)
            + " are unset or empty"
        )
    name, ignored = present[0], present[1:]
    value = environ[name]
    if name == "AIRA_CONFIG_YAML_B64":
        try:
            raw = base64.b64decode("".join(value.split()), validate=True)
        except binascii.Error, ValueError:
            raise ConfigError(
                "AIRA_CONFIG_YAML_B64 is not base64; set it to the output of `base64 -w0 <file>`"
            ) from None
    else:
        # The bytes the variable carried, even if they were not UTF-8: decoding is a step of its
        # own, with a refusal of its own.
        raw = value.encode("utf-8", "surrogateescape")
    return Source(name, raw), ignored


def rendered(source: Source) -> dict[str, str]:
    """The environment the YAML describes. Raises :class:`ConfigError`."""
    try:
        document = source.raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"the YAML is not UTF-8 (byte {exc.start})") from None
    values = render(parse_yaml(document))
    if not values:
        raise ConfigError(
            "the configuration sets no variable, and a file of none would start every service on "
            "its defaults"
        )
    return values


def file_text(values: Mapping[str, str], source: Source) -> str:
    """The environment file: a stamp naming the source and its SHA-256, then the values."""
    body = text(
        values,
        header=(
            "# Rendered by `python -m aira_common.config render`. Do not edit by hand: the next",
            "# deployment replaces it, and every AIRA process that loads it states its SHA-256.",
            f"{STAMP_SOURCE} {source.name}",
            f"{STAMP_DIGEST} {source.sha256}",
            "#",
            "# Secrets are deliberately absent: they come from HashiCorp Vault, or — for the one",
            "# credential Vault cannot supply — from VAULT_SECRET_ID or VAULT_SECRET_ID_FILE.",
            "",
        ),
    )
    # Read back by the grammar every process loads it with. A writer and a reader that disagree is
    # the defect a quoting rule exists to prevent, and here every service would find it at once.
    try:
        read_back = parse(body)
    except NotAnEnvFile as exc:
        raise ConfigError(f"the rendered file does not read back: {exc}") from None
    if read_back != dict(values):
        raise ConfigError("the rendered file does not read back as it was rendered")
    return body


def write_atomically(path: Path, content: bytes) -> bool:
    """Replace `path` with `content` whole, or leave it as it was. Returns whether it changed.

    A temporary file in the same directory — a rename across file systems is a copy — flushed to
    disk before the rename, and the directory after it, so a power cut brings back neither the old
    file nor half of the new one.
    """
    try:
        previous: bytes | None = path.read_bytes()
    except OSError:
        previous = None
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, MODE)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
    with contextlib.suppress(OSError):
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    return previous != content


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m aira_common.config", description=(__doc__ or "").splitlines()[0]
    )
    commands = parser.add_subparsers(dest="command", required=True)
    render_command = commands.add_parser("render", help="check the YAML and write the file")
    render_command.add_argument("--to", required=True, help="the environment file to write")
    render_command.add_argument("--from", dest="source", help="read the YAML from this file")
    render_command.add_argument(
        "--check", action="store_true", help="ask every plane in this image before writing"
    )
    check_command = commands.add_parser("check", help="check the YAML, write nothing")
    check_command.add_argument("--from", dest="source", help="read the YAML from this file")
    return parser.parse_args(argv)


def _hint(arguments: argparse.Namespace) -> str:
    """What a refusal leaves behind: `render` wrote nothing, and `check` never writes."""
    if arguments.command == "render":
        return UNCHANGED
    return "`check` writes nothing; it answers for the YAML alone"


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    from aira_common.logging import configure_logging, get_logger, process_named

    environ = os.environ if environ is None else environ
    arguments = _arguments(argv)
    configure_logging(environ.get("AIRA_LOG_LEVEL", "") or "INFO")
    process_named(PROCESS)
    log = get_logger("aira_common.config")

    try:
        source, ignored = read_source(arguments.source, environ)
    except ConfigError as exc:
        log.error("config_refused", error=str(exc), hint=_hint(arguments))
        return NOT_RENDERED
    if ignored:
        log.warning(
            "config_sources_ignored",
            config_source=source.name,
            variables=ignored,
            hint="the first source set is read; unset the others, so that nobody edits one of them",
        )
    try:
        values = rendered(source)
    except ConfigError as exc:
        log.error(
            "config_refused",
            config_source=source.name,
            config_sha256=source.sha256,
            error=str(exc),
            hint=_hint(arguments),
        )
        return NOT_RENDERED

    if arguments.command == "check" or arguments.check:
        checked = planes.check(values)
        for finding in checked.findings:
            if finding.for_vault:
                # Not the file's: Vault supplies this one, and the deployment's own start says
                # whether it did.
                log.info(
                    "config_finding_for_vault",
                    plane=finding.plane,
                    settings=list(finding.settings),
                    detail=finding.detail,
                )
            else:
                log.error(
                    "config_finding",
                    plane=finding.plane,
                    settings=list(finding.settings),
                    detail=finding.detail,
                )
        for plane in checked.asked:
            log.info(
                "config_checked",
                plane=plane,
                count=sum(1 for finding in checked.own if finding.plane == plane),
            )
        for plane in checked.absent:
            log.warning(
                "config_plane_not_here",
                plane=plane,
                hint=f"{PLANE_NAMES[plane]} is not in this image; `check` in its own image asks it",
            )
        if checked.own:
            log.error(
                "config_refused",
                config_source=source.name,
                config_sha256=source.sha256,
                error=f"{len(checked.own)} finding(s) a plane would refuse to start on",
                hint=_hint(arguments),
            )
            return FINDING

    if arguments.command == "check":
        log.info(
            "config_accepted",
            config_source=source.name,
            config_sha256=source.sha256,
            count=len(values),
        )
        return ACCEPTED

    target = Path(arguments.to)
    try:
        content = file_text(values, source).encode("utf-8")
        changed = write_atomically(target, content)
    except ConfigError as exc:
        log.error("config_refused", config_source=source.name, error=str(exc), hint=UNCHANGED)
        return NOT_RENDERED
    except OSError as exc:
        log.error(
            "config_refused",
            config_source=source.name,
            env_file=str(target),
            error=f"the file cannot be written ({exc.strerror or type(exc).__name__})",
            hint=UNCHANGED,
        )
        return NOT_RENDERED
    log.info(
        "config_rendered",
        config_source=source.name,
        config_sha256=source.sha256,
        env_file=str(target),
        env_file_sha256=sha256_of(content),
        env_file_changed=changed,
        variables=sorted(values),
        count=len(values),
    )
    return ACCEPTED

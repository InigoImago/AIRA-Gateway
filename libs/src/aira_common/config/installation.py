"""An installation's YAML, as the environment both planes already read (`FRD-158`).

## Why a renderer and not a settings source

AIRA's configuration contract is `AIRA_*` environment variables, with Vault ranked above them
(`FRD-116`). A YAML file could have been a fourth settings source — and would then be a *second*
answer to "where does this value come from", read at a different moment on each plane. The file is
the one place an integrator edits, so it renders **into** the existing contract rather than beside
it: into a `.env` that Compose interpolates (`tools/config_render.py`), or into the environment
file every process loads at its start (`python -m aira_common.config render`).

## The shape

Each section is a prefix; each key completes it. `postgres.host` is `AIRA_POSTGRES_HOST`. Five
kinds of section say something else:

- `core:` — keys used unprefixed, for settings that belong to no system (`AIRA_CURRENCY`).
- `vault:` — emitted as `VAULT_*`, because those are read before any settings object exists.
- `env:` — each key is a variable's whole name, written with the case it has, for what is no
  setting: a CA bundle, a proxy, an OpenTelemetry SDK variable.
- `secrets:` — prose: what the file deliberately does not hold.
- a section whose name begins with `x_` — the deployment's own values (the host, the version),
  kept in the same file for whoever deploys it, as `x-` is in a Compose file. It renders nothing.

Nothing here maps names by hand. A hand-written table between YAML and settings is a third place to
forget a field, and `tools/tests/test_the_config_examples_are_real.py` checks the result against
the real settings classes in both directions instead.

## Refused, and never by quoting a value

A value that authenticates belongs in Vault; asking for that in a comment is what `LESSONS.md`
calls a written-down danger, so this raises instead. Refused as well: what would make the file mean
something other than it says — a key the YAML repeats, one variable set by two keys, a name no
environment can hold — and the three variables that are how the file is found. Every message names
the key and never the value, because the same message is a log line in the `config` container
(`FRD-631`).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from aira_common.config.credentials import CREDENTIALS, VAULT_CREDENTIALS, is_credential
from aira_common.envfile import NAME
from aira_common.envfile import VARIABLE as ENV_FILE_VARIABLE

#: Emitted under their own names because they are read before the settings exist.
VAULT_SECTION = "vault"
#: Its keys are settings that belong to no external system.
CORE_SECTION = "core"
#: Its keys are variables' names, written as they are.
VERBATIM_SECTION = "env"
#: Prose, not configuration: a list of what this file deliberately does not hold.
DESCRIPTIVE_SECTIONS = frozenset({"secrets"})
#: A section for the deployment's own values, which renders nothing.
DEPLOYMENT_PREFIX = "x_"

#: Where `python -m aira_common.config` reads the YAML from when no file is named, in that order.
SOURCE_VARIABLES = ("AIRA_CONFIG_YAML_B64", "AIRA_CONFIG_YAML")
#: How the file is found and read. Set inside it, each would mean nothing — the process reads them
#: before the file — or hand the next render its own output.
RESERVED = frozenset({ENV_FILE_VARIABLE, *SOURCE_VARIABLES})

#: Refused outright. Every one of these is a credential, and the file that holds them is Vault.
#: `render` also refuses a credential-shaped name no setting declares (`is_credential`).
FORBIDDEN = CREDENTIALS | VAULT_CREDENTIALS

#: The prefixes of the names AIRA reads as settings — in capitals, as every settings class reads
#: them.
SETTING_PREFIXES = ("AIRA_", "VAULT_")

#: A password inside a URL: `scheme://user:password@host`. A user without a password is not one.
PASSWORD_IN_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/?#@\s:]*:[^/?#@\s]+@")


class ConfigError(Exception):
    """The file describes something that cannot be rendered. Names the key, never a value."""


def _scalar(value: Any) -> str:
    """One YAML value as one environment value.

    `True` becomes `true`, not `True`: these are read by Pydantic on one plane and by Django on the
    other, and only the lower-case spelling is understood by both. A list becomes a comma-joined
    string, which is the form every list-shaped setting here already parses.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ",".join(_scalar(item) for item in value)
    return str(value)


def _name(section: str, key: str) -> str:
    if section == VAULT_SECTION:
        return f"VAULT_{key}".upper()
    if section == CORE_SECTION:
        return f"AIRA_{key}".upper()
    if section == VERBATIM_SECTION:
        return key
    return f"AIRA_{section}_{key}".upper()


def render(document: Any) -> dict[str, str]:
    """The environment this document describes, as `{NAME: value}`."""
    if not isinstance(document, dict):
        raise ConfigError("the file's top level must be a mapping of sections")

    out: dict[str, str] = {}
    set_by: dict[str, str] = {}
    for section, body in document.items():
        if not isinstance(section, str):
            raise ConfigError(f"a section is named {section!r}, which is not text; quote it")
        if section.startswith(DEPLOYMENT_PREFIX) or section in DESCRIPTIVE_SECTIONS:
            continue
        if body is None:
            continue
        if not isinstance(body, dict):
            raise ConfigError(f"section '{section}' must be a mapping, not {type(body).__name__}")
        for key, value in body.items():
            if not isinstance(key, str):
                raise ConfigError(
                    f"section '{section}' has a key {key!r} that is not text; quote it"
                )
            where = f"{section}.{key}"
            if isinstance(value, dict):
                raise ConfigError(
                    f"'{where}' is a mapping. This file is two levels deep: a section, then its "
                    "settings."
                )
            name = _name(section, key)
            if not NAME.fullmatch(name):
                raise ConfigError(
                    f"'{where}' would set {name!r}, which is not a variable's name: letters, "
                    "digits and underscores, not beginning with a digit"
                )
            if (
                section == VERBATIM_SECTION
                and name != name.upper()
                and name.upper().startswith(SETTING_PREFIXES)
            ):
                raise ConfigError(
                    f"'{where}' names a setting in small letters, and AIRA reads its settings in "
                    f"capitals: write {name.upper()}"
                )
            if name in RESERVED:
                raise ConfigError(
                    f"'{where}' would set {name}, which is how the configuration is found, never "
                    "part of it"
                )
            if name in FORBIDDEN or is_credential(name.upper()):
                raise ConfigError(
                    f"'{where}' would set {name}, which is a credential. "
                    + (
                        "A credential has no place in this file: one AIRA reads belongs in "
                        "HashiCorp Vault, any other in the deployment's own secret store."
                        if section == VERBATIM_SECTION
                        else "It belongs in HashiCorp Vault — see the `secrets:` section of the "
                        "examples."
                    )
                )
            rendered = _scalar(value)
            if PASSWORD_IN_URL.search(rendered):
                raise ConfigError(
                    f"'{where}' carries a password inside a URL (user:password@). A password is a "
                    "credential: it belongs in HashiCorp Vault, or in the deployment's own secret "
                    "store for a variable AIRA does not read."
                )
            if name in set_by:
                raise ConfigError(
                    f"'{where}' and '{set_by[name]}' both set {name}; which of the two the "
                    "deployment used would be decided by their order in the file"
                )
            set_by[name] = where
            out[name] = rendered
    return out


class _OneKeyOnce(yaml.SafeLoader):
    """PyYAML's safe loader, refusing a mapping that names one key twice.

    PyYAML keeps the second of two equal keys and says nothing — so a second `postgres:` section
    pasted at the end of the file silently replaces the first, the one somebody reads.
    """

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: dict[Any, int] = {}
        for key_node, _ in node.value:
            # A merge key (`<<: *defaults`) is followed by keys that override what it merged in,
            # which is what it is for.
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = self.construct_object(key_node, deep=True)
            line = key_node.start_mark.line + 1
            try:
                if key in seen:
                    raise ConfigError(
                        f"line {line} sets {key!r} again; line {seen[key]} set it first, and only "
                        "one of the two would count"
                    )
                seen[key] = line
            except TypeError:
                # An unhashable key: the base class says what is wrong with that.
                continue
        return super().construct_mapping(node, deep=deep)


def parse_yaml(text: str) -> Any:
    """The document `text` holds, or :class:`ConfigError` saying where it does not parse.

    **Where, never what.** PyYAML's own message quotes the line it stopped at, and that line may be
    a value — so the refusal names the line, the column and the problem, and nothing else.
    """
    try:
        return yaml.load(text, Loader=_OneKeyOnce) or {}  # noqa: S506 — a SafeLoader subclass
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        where = f"line {mark.line + 1}, column {mark.column + 1}" if mark else "an unknown place"
        problem = exc.problem or exc.context or "it does not parse"
        raise ConfigError(f"the YAML does not parse at {where}: {problem}") from None
    except yaml.YAMLError as exc:
        raise ConfigError(f"the YAML does not parse ({type(exc).__name__})") from None


def load(path: Path) -> Any:
    """The document in the file at `path`."""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path} is not UTF-8 (byte {exc.start})") from None
    return parse_yaml(text)

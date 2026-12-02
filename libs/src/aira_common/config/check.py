"""Would a plane start on this environment? Asked of the plane itself, before anything runs on it.

What `tools/config_check.py` has asked since `make config-check` existed, now also asked from
inside an image by `python -m aira_common.config` (`FRD-158`). **Both answers come from the
product's own code** — each plane's settings class and its `unsafe_settings` — in a subprocess that
starts with no configuration at all and then takes the rendered environment exactly as a process
takes its environment file at its start. A re-implementation of `unsafe_settings` would agree with
itself and not with the service.

**An image carries one plane.** The gateway's cannot import Management's settings class, nor
Management's the gateway's, so each image asks the planes it has (:func:`here`) and says which it
could not ask; the other image's `check` asks that one.

**A finding is a sentence, and a sentence may quote a value**: an issuer's address, a group's path,
a rate. The sentence goes into a log line, so every rendered value in it is replaced by its
variable's name (:func:`masked`) — the `config` container's log says what is wrong and where,
never what a setting is.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from aira_common.config.installation import FORBIDDEN


@dataclass(frozen=True, slots=True)
class Plane:
    """Where a plane's settings class and start-up check live."""

    package: str
    module: str
    settings_class: str
    checker_module: str


PLANES: dict[str, Plane] = {
    "gateway": Plane(
        package="aira_gateway",
        module="aira_gateway.config",
        settings_class="GatewaySettings",
        checker_module="aira_gateway.security",
    ),
    "management": Plane(
        package="aira_management",
        module="aira_management.config.app_settings",
        settings_class="ManagementSettings",
        checker_module="aira_management.config.security",
    ),
}

#: One probe per plane: take the environment from stdin, import the settings class, hand back what
#: it refuses. A program rather than a function because it must run with a **clean** environment,
#: and the only honest way to get one is a process that never had ours.
#:
#: - The values arrive on stdin and are set **after** the interpreter started, as the environment
#:   file is: a value the interpreter reads at its start (`PYTHONPATH`) changes no service, so it
#:   must not change the probe either.
#: - `_env_file=None`: the settings classes read a `.env` in the working directory, and a
#:   developer's own would answer for the deployment, which has none.
#: - A validation error is described by where and what, never by its input, which is a value.
_PROBE = """
import json, os, sys
sys.path[:0] = {paths!r}
os.environ.update(json.load(sys.stdin))
def described(exc):
    errors = getattr(exc, "errors", None)
    if callable(errors):
        try:
            return "; ".join(
                ".".join(str(part) for part in error.get("loc", ())) + ": " + str(error.get("msg"))
                for error in errors()
            )
        except Exception:                     # noqa: BLE001 — fall back to the type and message
            pass
    return f"{{type(exc).__name__}}: {{exc}}"
try:
    from {module} import {settings_class} as S
    from {checker_module} import unsafe_settings
    print(json.dumps({{"ok": True, "problems": unsafe_settings(S(_env_file=None))}}))
except Exception as exc:                      # noqa: BLE001 — the message is the finding
    print(json.dumps({{"ok": False, "error": described(exc)}}))
"""

#: The probe's own environment: enough to start an interpreter, nothing that configures one.
PROBE_ENVIRONMENT = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}


def here() -> tuple[str, ...]:
    """The planes this interpreter can import — both in a checkout, one in an image.

    Asked of the top-level package only: finding a module inside it would import the package, and
    a plane's package loads the environment file when it is imported.
    """
    return tuple(name for name, plane in PLANES.items() if importlib.util.find_spec(plane.package))


def ask(
    plane: str,
    environment: Mapping[str, str],
    *,
    paths: Iterable[str] = (),
    cwd: str | None = None,
    timeout: float = 120.0,
) -> dict[str, object]:
    """What one plane says about `environment`: ``{"ok": True, "problems": [...]}`` or
    ``{"ok": False, "error": "..."}``."""
    spec = PLANES[plane]
    probe = _PROBE.format(
        paths=list(paths),
        module=spec.module,
        settings_class=spec.settings_class,
        checker_module=spec.checker_module,
    )
    try:
        result = subprocess.run(  # noqa: S603 — this interpreter, and a program written above
            [sys.executable, "-c", probe],
            input=json.dumps(dict(environment)),
            capture_output=True,
            text=True,
            env=dict(PROBE_ENVIRONMENT),
            cwd=cwd,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"the {plane} did not answer within {timeout:.0f} s"}
    if result.returncode != 0 or not result.stdout.strip():
        return {"ok": False, "error": (result.stderr or "no output").strip()[-400:]}
    answer: dict[str, object] = json.loads(result.stdout.splitlines()[-1])
    return answer


#: A variable's name, as a sentence about settings spells it.
_SETTING = re.compile(r"\b(?:AIRA|VAULT)_[A-Z0-9_]+\b")
#: A value made only of letters is a word of the sentence's own as often as it is the value —
#: `PLAINTEXT`, `production`, `none` — and names nothing about an installation; nor does a number,
#: a port, a timeout or a count. Every other value — an address, a path, a group, a rate, a name
#: with a space or a dot in it — is the installation's own.
_A_WORD = re.compile(r"[A-Za-z]+")
_A_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
#: Shorter than this, a value is a flag or a stage letter, and replacing it would garble the
#: sentence it stands in.
SHORTEST_MASKED = 3
#: Longer than this, even a word of letters only is the installation's own.
LONGEST_WORD = 15


def settings_named(sentence: str) -> tuple[str, ...]:
    """The variables a sentence is about, in the order it names them, each once."""
    return tuple(dict.fromkeys(_SETTING.findall(sentence)))


def is_masked(value: str) -> bool:
    """Whether a value is the installation's own and is never written into a line."""
    if len(value) < SHORTEST_MASKED or _A_NUMBER.fullmatch(value):
        return False
    return not _A_WORD.fullmatch(value) or len(value) > LONGEST_WORD


def masked(sentence: str, values: Mapping[str, str]) -> str:
    """`sentence` with every value of `values` it quotes replaced by ``<NAME>``.

    Wherever it occurs, not only as a whole word: an address inside a URL is still the address.
    Longest first, so a value that contains another is replaced whole and not in pieces.
    """
    candidates = sorted(
        ((value, name) for name, value in values.items() if is_masked(value)),
        key=lambda pair: -len(pair[0]),
    )
    for value, name in candidates:
        sentence = sentence.replace(value, f"<{name}>")
    return sentence


@dataclass(frozen=True, slots=True)
class Finding:
    """One thing a plane would refuse: whose, about which settings, in a sentence with no value."""

    plane: str
    detail: str
    settings: tuple[str, ...]
    #: A credential the file rightly leaves to Vault: said, and not counted against the file.
    for_vault: bool


@dataclass(frozen=True, slots=True)
class Checked:
    """Which planes were asked, which this image could not ask, and what they said."""

    asked: tuple[str, ...]
    absent: tuple[str, ...]
    findings: tuple[Finding, ...]

    @property
    def own(self) -> tuple[Finding, ...]:
        """What the file has to answer for."""
        return tuple(finding for finding in self.findings if not finding.for_vault)


def check(
    values: Mapping[str, str], *, planes: Iterable[str] | None = None, paths: Iterable[str] = ()
) -> Checked:
    """Ask every plane in `planes` — by default every plane this image carries — about `values`,
    with no Vault: a credential the planes miss is Vault's half, not the file's."""
    environment = {name: value for name, value in values.items() if not name.startswith("VAULT_")}
    asked = tuple(planes) if planes is not None else here()
    findings: list[Finding] = []
    for plane in asked:
        answer = ask(plane, environment, paths=paths)
        if not answer.get("ok"):
            error = str(answer.get("error"))
            findings.append(
                Finding(plane, masked(error, values), settings_named(error), for_vault=False)
            )
            continue
        problems = answer.get("problems")
        for problem in problems if isinstance(problems, list) else []:
            named = settings_named(str(problem))
            findings.append(
                Finding(
                    plane,
                    masked(str(problem), values),
                    named,
                    # Split on the renderer's own list, so the two cannot drift apart.
                    for_vault=any(name in FORBIDDEN for name in named),
                )
            )
    absent = tuple(name for name in PLANES if name not in asked)
    return Checked(asked=asked, absent=absent, findings=tuple(findings))

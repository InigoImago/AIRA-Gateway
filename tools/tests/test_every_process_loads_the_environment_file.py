"""Every process either image starts loads `AIRA_ENV_FILE` before it reads anything (`FRD-158`).

The ticket's acceptance 4: *`AIRA_ENV_FILE` names a missing file — gateway, Management and the
workers do not start, and name the path.* The guarantee is structural — the gateway's and
Management's package `__init__` loads the file, and a package's `__init__` runs before any of its
modules — so it is checked the way it would break: **each command the images and the Compose files
actually run** is started with a file that is not there, and must refuse with the path, before it
binds a port, reaches a database or reads a setting.

The commands are read from the Dockerfiles and the Compose files rather than listed here, so a
process added to either is checked the day it is added. A list in this file would be the one place
nobody updates.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import compose_files
import pytest

ROOT = Path(__file__).resolve().parents[2]
BIN = Path(sys.executable).parent

#: Where each image runs a command from, as its Dockerfile and its Compose services say.
IMAGES = {
    "gateway": {"dockerfile": ROOT / "gateway" / "Dockerfile", "cwd": ROOT / "gateway"},
    "management": {
        "dockerfile": ROOT / "management" / "backend" / "Dockerfile",
        "cwd": ROOT / "management" / "backend",
    },
}

#: Started by hand, from either image, by somebody holding `docker exec`: the gateway's key CLI
#: (`docs/deployment/integrated.md`) and any Django command.
BY_HAND = [
    ("gateway", ["python", "-m", "aira_gateway.cli", "api-key", "revoke", "--prefix", "x"]),
    ("management", ["python", "manage.py", "check"]),
]

#: Run from these images and not AIRA's own processes, each for a stated reason:
#: - the `config` service renders the file and never loads one (`aira_common.config.cli`) — on the
#:   first deployment there is none;
#: - the load test's upstream double (`tools/loadtest/modelsim.py`) is a stand-in for a vendor that
#:   happens to use the gateway's Python, and reads no AIRA setting.
NOT_AIRA_PROCESSES = re.compile(r"aira_common\.config\b|\btools\.loadtest\.")


def _exec_form(instruction: str, text: str) -> list[list[str]]:
    """Every JSON-array form of `instruction` in a Dockerfile, continuation lines joined."""
    joined = re.sub(r"\\\n\s*", " ", text)
    return [
        json.loads(match.group(1))
        for match in re.finditer(
            rf"^{instruction}\s+(?:--\S+\s+)*(?:CMD\s+)?(\[.*\])", joined, re.M
        )
    ]


def _image_of(service: dict[str, object]) -> str | None:
    build = service.get("build")
    dockerfile = build.get("dockerfile", "") if isinstance(build, dict) else ""
    image = str(service.get("image") or "")
    for name in IMAGES:
        if f"aira-{name}" in image or str(dockerfile).startswith(
            "management/backend" if name == "management" else name
        ):
            return name
    return None


def _defaulted(argument: str) -> str:
    """A Compose `${VAR:-default}` as Compose would interpolate it with nothing set."""
    return re.sub(r"\$\{[A-Z0-9_]+:-([^}]*)\}", r"\1", argument)


def commands() -> list[tuple[str, list[str]]]:
    found: list[tuple[str, list[str]]] = []
    for image, spec in IMAGES.items():
        text = Path(spec["dockerfile"]).read_text()
        found += [(image, argv) for argv in _exec_form("CMD", text)]
        found += [(image, argv) for argv in _exec_form("HEALTHCHECK", text)]
    for path in sorted(compose_files.COMPOSE_DIR.glob("docker-compose*.yml")):
        for service in (compose_files.load(path).get("services") or {}).values():
            image = _image_of(service)
            command = service.get("command")
            if image is None or not command:
                continue
            argv = command if isinstance(command, list) else shlex.split(command)
            found.append((image, [_defaulted(str(argument)) for argument in argv]))
    found += BY_HAND
    unique = {(image, tuple(argv)) for image, argv in found}
    return sorted((image, list(argv)) for image, argv in unique)


def _id(case: tuple[str, list[str]]) -> str:
    return f"{case[0]}: {' '.join(case[1])}"


def _run(image: str, argv: list[str], environment: dict[str, str]) -> subprocess.CompletedProcess:
    executable = BIN / argv[0]
    if argv[0] == "python":
        executable = Path(sys.executable)
    return subprocess.run(  # noqa: S603 — the images' own command lines
        [str(executable), *argv[1:]],
        cwd=IMAGES[image]["cwd"],
        env={
            "PATH": f"{BIN}:/usr/bin:/bin",
            "DJANGO_SETTINGS_MODULE": "aira_management.config.settings",
            "PYTHONDONTWRITEBYTECODE": "1",
            **environment,
        },
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_the_commands_are_found() -> None:
    """A reader that found nothing would pass every case below by having none."""
    found = {" ".join(argv) for _, argv in commands()}
    for expected in (
        "uvicorn aira_gateway.main:app",
        "uvicorn aira_management.config.asgi:application",
        "python -m aira_gateway.consumer.worker",
        "python -m aira_gateway.retention --loop",
        "alembic upgrade head",
        "python manage.py migrate --noinput",
        "python manage.py relay --loop",
        "python -m aira_common.healthcheck",
    ):
        assert any(command.startswith(expected) for command in found), (expected, sorted(found))


@pytest.mark.parametrize(
    "case",
    [case for case in commands() if not NOT_AIRA_PROCESSES.search(" ".join(case[1]))],
    ids=_id,
)
def test_a_missing_file_stops_every_process_with_its_path(
    case: tuple[str, list[str]], tmp_path: Path
) -> None:
    image, argv = case
    missing = tmp_path / "run" / "aira" / "aira.env"

    result = _run(image, argv, {"AIRA_ENV_FILE": str(missing)})

    said = result.stdout + result.stderr
    assert result.returncode != 0, said
    assert str(missing) in said, said
    assert "does not start on its defaults" in said or "AIRA_ENV_FILE names" in said, said


def test_the_config_service_renders_whatever_file_it_is_handed(tmp_path: Path) -> None:
    """The one process that must not load a file: it writes it, and on the first deployment there
    is none."""
    target = tmp_path / "aira.env"
    result = _run(
        "gateway",
        ["python", "-m", "aira_common.config", "render", "--to", str(target)],
        {
            "AIRA_ENV_FILE": str(tmp_path / "not-yet.env"),
            "AIRA_CONFIG_YAML": "core:\n  environment: local\n",
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert target.is_file()


def test_a_planes_own_value_wins_over_the_file_both_planes_read(tmp_path: Path) -> None:
    """The ticket's acceptance 5: `AIRA_POSTGRES_DB: aira_mgmt` on Management's services wins over
    `postgres.db` in the YAML, and the gateway reads the file's."""
    settings = tmp_path / "aira.env"
    settings.write_text("AIRA_POSTGRES_DB=aira_gateway\nAIRA_POSTGRES_HOST=db.example.com\n")
    read = (
        "import {module} as m; s = m.{cls}(_env_file=None); print(s.postgres_db, s.postgres_host)"
    )
    gateway = _run(
        "gateway",
        ["python", "-c", read.format(module="aira_gateway.config", cls="GatewaySettings")],
        {"AIRA_ENV_FILE": str(settings)},
    )
    management = _run(
        "management",
        [
            "python",
            "-c",
            read.format(module="aira_management.config.app_settings", cls="ManagementSettings"),
        ],
        {"AIRA_ENV_FILE": str(settings), "AIRA_POSTGRES_DB": "aira_mgmt"},
    )
    assert gateway.stdout.split()[-2:] == ["aira_gateway", "db.example.com"], gateway.stderr
    assert management.stdout.split()[-2:] == ["aira_mgmt", "db.example.com"], management.stderr


def test_the_suite_itself_does_not_load_one() -> None:
    """The root conftest removes `AIRA_ENV_FILE` before the first plane is imported."""
    assert "AIRA_ENV_FILE" not in os.environ

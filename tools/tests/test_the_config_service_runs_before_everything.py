"""`docker-compose.config-service.yml`: one YAML in, every AIRA process set by it (`FRD-158`).

Read as Compose itself merges it — `docker compose config` over the applications file, the release
overlay and this one — because a model of Compose's merge agrees with Compose only until the shape
changes (`LESSONS.md`). What the composition has to say:

- **every AIRA process loads the file**, and is started with nothing else that the file could
  lose to — `AIRA_ENV_FILE`, and Management's own database;
- **every one waits for `config` and restarts when it changes**, so a changed YAML reaches the
  processes on this `up`, not on the next reboot;
- **`config` waits for Management's half of the check**, which only Management's image can ask;
- **the YAML reaches the two configuration services and nothing else**, and they need no network;
- **no path of the checkout is mounted**: with a remote Docker daemon it names a directory on the
  host that is not there.
"""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import compose_files
import pytest

ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = "/run/aira/aira.env"
CONFIGURATION = {"config", "config-check"}
#: Started with a value of their own: Management's second database on the same server.
OWN_DATABASE = {"management-migrate", "management", "management-relay"}

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="no Docker on this machine")


@pytest.fixture(scope="module")
def merged() -> dict[str, Any]:
    environment = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(ROOT),
        "AIRA_STACK": "aira-config-service-test",
        "AIRA_VERSION": "v0.0.0-test",
        "AIRA_CONFIG_YAML_B64": base64.b64encode(b"core:\n  environment: local\n").decode(),
    }
    result = subprocess.run(  # noqa: S603 — Compose's own reading, nothing started
        [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            *compose_files.args(compose_files.CONFIGURED_RELEASE),
            "config",
            "--format",
            "json",
        ],
        cwd=compose_files.COMPOSE_DIR,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    document: dict[str, Any] = json.loads(result.stdout)
    return document


def _aira(merged: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        name: service
        for name, service in merged["services"].items()
        if name not in CONFIGURATION
        and any(f"aira-{image}" in service.get("image", "") for image in ("gateway", "management"))
        or name == "frontend"
    }


def test_every_aira_process_is_configured_by_the_file_alone(merged: dict[str, Any]) -> None:
    services = _aira(merged)
    assert set(services) >= {
        "gateway-migrate",
        "management-migrate",
        "gateway",
        "gateway-consumer",
        "gateway-retention",
        "management",
        "management-relay",
        "frontend",
    }, sorted(services)
    for name, service in services.items():
        expected = {"AIRA_ENV_FILE": ENV_FILE}
        if name in OWN_DATABASE:
            expected["AIRA_POSTGRES_DB"] = "aira_mgmt"
        assert service.get("environment") == expected, name


def test_every_process_waits_for_the_file_and_restarts_when_it_changes(
    merged: dict[str, Any],
) -> None:
    for name, service in _aira(merged).items():
        dependency = service["depends_on"]["config"]
        assert dependency["condition"] == "service_completed_successfully", name
        assert dependency["restart"] is True, name
        mounts = [
            volume for volume in service.get("volumes", []) if volume.get("source") == "aira-config"
        ]
        assert [(m["target"], m.get("read_only")) for m in mounts] == [("/run/aira", True)], name


def test_the_file_is_written_only_after_both_planes_accepted_the_yaml(
    merged: dict[str, Any],
) -> None:
    services = merged["services"]
    config, check = services["config"], services["config-check"]

    assert "aira-gateway" in config["image"] and "aira-management" in check["image"]
    assert config["command"] == [
        "python",
        "-m",
        "aira_common.config",
        "render",
        "--to",
        ENV_FILE,
        "--check",
    ]
    assert check["command"] == ["python", "-m", "aira_common.config", "check"]
    assert config["depends_on"] == {
        "config-check": {"condition": "service_completed_successfully", "required": True}
    }
    for service in (config, check):
        assert service["restart"] == "no"
        assert service["network_mode"] == "none"
        assert set(service["environment"]) == {"AIRA_CONFIG_YAML_B64"}
    (volume,) = config["volumes"]
    assert (volume["source"], volume["target"], volume.get("read_only")) == (
        "aira-config",
        "/run/aira",
        None,
    )


def test_the_yaml_reaches_the_configuration_services_and_no_other(merged: dict[str, Any]) -> None:
    for name, service in merged["services"].items():
        if name not in CONFIGURATION:
            assert "AIRA_CONFIG_YAML_B64" not in (service.get("environment") or {}), name


def test_no_file_of_the_checkout_is_mounted(merged: dict[str, Any]) -> None:
    """With `DOCKER_HOST` naming another machine, a relative bind mount is resolved against the CI
    agent's workspace and then looked for on the host, where Docker creates an empty directory in
    its place — and a secret-id that is a directory is a Vault login that fails."""
    for name, service in merged["services"].items():
        for volume in service.get("volumes", []):
            if volume.get("type") == "bind":
                assert not Path(volume["source"]).is_relative_to(ROOT), (name, volume["source"])


def test_no_topic_is_created_for_somebody_else_s_broker(merged: dict[str, Any]) -> None:
    assert "kafka-topics" not in merged["services"]


def test_the_images_carry_a_directory_the_service_may_write() -> None:
    """A named volume starts as a copy of the directory it is mounted on, owner included, and the
    services run as `aira`: without `/run/aira` owned by it, `config` could not write the file into
    a volume Docker created as root."""
    for dockerfile in (
        ROOT / "gateway" / "Dockerfile",
        ROOT / "management" / "backend" / "Dockerfile",
    ):
        text = dockerfile.read_text()
        assert "install -d -o aira -g aira -m 0755 /run/aira" in text, dockerfile
        assert text.index("/run/aira") < text.index("USER aira"), dockerfile

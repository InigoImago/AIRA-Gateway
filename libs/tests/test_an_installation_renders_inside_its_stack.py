"""An installation's YAML becomes the environment file in the stack, or nothing does (`FRD-158`).

The one-shot `config` service runs `python -m aira_common.config render --check` in the gateway's
image (and `check` in Management's) on the YAML a deployment hands it, and writes the file every
other service loads at its start. What these tests hold it to:

- **the rules of the shape** — `x_` sections render nothing, `env:` names variables as they are,
  and every way a file could mean something other than it says is refused by its key;
- **nothing is written that a plane would refuse, or that would not read back** — and a refusal
  leaves the previous file in force;
- **no line says a value** — the ticket's acceptance 8, checked against every line of a run.
"""

from __future__ import annotations

import base64
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from aira_common import envfile
from aira_common.config import check as planes
from aira_common.config import cli
from aira_common.config.installation import ConfigError, parse_yaml, render

ROOT = Path(__file__).resolve().parents[2]
INTEGRATED = ROOT / "config" / "integrated.example.yaml"

# ---------------------------------------------------------------------------------------------
# The shape
# ---------------------------------------------------------------------------------------------


def test_a_deployment_section_renders_nothing_whatever_its_shape() -> None:
    """The ticket's `x_deploy` — the host and the version, for whoever deploys — beside the
    installation's own settings, in the same file."""
    document = parse_yaml(
        """
x_deploy:
  docker_host: tcp://host.example:2376
  aira_version: v0.1.19
  nested: {anything: [1, 2, {deeper: true}]}
x_notes: a sentence
x_list: [a, b]
core:
  environment: production
"""
    )
    assert render(document) == {"AIRA_ENVIRONMENT": "production"}


def test_the_env_section_names_variables_as_they_are_written() -> None:
    document = {
        "env": {
            "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt",
            "https_proxy": "http://proxy.example:3128",
            "NO_PROXY": ["localhost", ".example"],
            "OTEL_RESOURCE_ATTRIBUTES": "deployment.environment=t",
            "AIRA_SOMETHING_NEW": True,
        }
    }
    assert render(document) == {
        "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt",
        "https_proxy": "http://proxy.example:3128",
        "NO_PROXY": "localhost,.example",
        "OTEL_RESOURCE_ATTRIBUTES": "deployment.environment=t",
        "AIRA_SOMETHING_NEW": "true",
    }


@pytest.mark.parametrize(
    ("document", "said"),
    [
        ({"env": {"aira_log_level": "DEBUG"}}, "write AIRA_LOG_LEVEL"),
        ({"env": {"Vault_Addr": "https://v"}}, "write VAULT_ADDR"),
        ({"env": {"NOT-A-NAME": "x"}}, "not a variable's name"),
        ({"env": {"1ST": "x"}}, "not a variable's name"),
        ({"x-deploy": {"host": "x"}}, "not a variable's name"),
        ({"env": {True: "x"}}, "not text"),
        ({1: {"a": "x"}}, "not text"),
        ({"env": {"MY_TOKEN": "x"}}, "credential"),
        ({"env": {"smtp_password": "x"}}, "credential"),
        ({"env": {"AIRA_POSTGRES_PASSWORD": "x"}}, "credential"),
        ({"env": {"VAULT_SECRET_ID": "x"}}, "credential"),
        ({"postgres": {"password": "x"}}, "HashiCorp Vault"),
        ({"env": {"AIRA_ENV_FILE": "/run/aira/aira.env"}}, "how the configuration is found"),
        ({"core": {"env_file": "/run/aira/aira.env"}}, "how the configuration is found"),
        ({"config": {"yaml_b64": "eA=="}}, "how the configuration is found"),
        ({"redis": {"url": "redis://:hunter2@redis.example:6379/0"}}, "password inside a URL"),
        ({"env": {"HTTPS_PROXY": "http://svc:hunter2@proxy.example:3128"}}, "password inside"),
        (
            {"core": {"postgres_host": "a"}, "postgres": {"host": "b"}},
            "'postgres.host' and 'core.postgres_host' both set AIRA_POSTGRES_HOST",
        ),
        (
            {"postgres": {"host": "a"}, "env": {"AIRA_POSTGRES_HOST": "b"}},
            "both set AIRA_POSTGRES_HOST",
        ),
        ({"postgres": "a string"}, "must be a mapping"),
        ({"postgres": {"host": {"name": "a"}}}, "two levels deep"),
        (["not", "a", "mapping"], "top level"),
    ],
)
def test_a_file_that_would_mean_something_else_is_refused_by_its_key(
    document: Any, said: str
) -> None:
    with pytest.raises(ConfigError) as refused:
        render(document)
    assert said in str(refused.value)
    assert "hunter2" not in str(refused.value)


def test_a_user_in_a_url_without_a_password_is_not_a_credential() -> None:
    assert render({"env": {"HTTPS_PROXY": "http://svc@proxy.example:3128"}}) == {
        "HTTPS_PROXY": "http://svc@proxy.example:3128"
    }


def test_a_key_the_yaml_repeats_is_refused_with_both_lines() -> None:
    """PyYAML keeps the second of two keys and says nothing, so a section pasted again at the end
    of a file silently replaced the one somebody reads."""
    with pytest.raises(ConfigError, match=r"line 4 sets 'postgres' again; line 1 set it first"):
        parse_yaml("postgres:\n  host: a\ncore: {}\npostgres:\n  host: b\n")
    with pytest.raises(ConfigError, match=r"line 3 sets 'host' again; line 2 set it first"):
        parse_yaml("postgres:\n  host: a\n  host: b\n")


def test_a_merge_key_may_be_overridden_as_merging_intends() -> None:
    document = parse_yaml(
        "x_defaults: &defaults\n  host: a\n  port: 1\npostgres:\n  <<: *defaults\n  host: b\n"
    )
    assert render(document) == {"AIRA_POSTGRES_HOST": "b", "AIRA_POSTGRES_PORT": "1"}


def test_a_yaml_that_does_not_parse_names_the_place_and_never_the_text() -> None:
    with pytest.raises(ConfigError) as refused:
        parse_yaml("postgres:\n  host: a\n  password: hunter2: more\n")
    message = str(refused.value)
    assert message.startswith("the YAML does not parse at line 3, column")
    assert "hunter2" not in message and "password" not in message


# ---------------------------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------------------------


def _lines(output: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def _run(
    capsys: pytest.CaptureFixture[str], argv: list[str], environ: dict[str, str]
) -> tuple[int, list[dict[str, Any]]]:
    code = cli.main(argv, environ=environ)
    return code, _lines(capsys.readouterr().out)


def _event(lines: list[dict[str, Any]], name: str) -> dict[str, Any]:
    found = [line for line in lines if line["event"] == name]
    assert len(found) == 1, [line["event"] for line in lines]
    return found[0]


LOCAL = "core:\n  environment: local\npostgres:\n  host: db.internal.example\n"


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def test_render_writes_the_file_every_process_loads(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "aira.env"
    code, lines = _run(
        capsys,
        ["render", "--to", str(target)],
        {"AIRA_CONFIG_YAML_B64": _b64(LOCAL + "x_deploy:\n  host: h\nenv:\n  SSL_CERT_FILE: /c\n")},
    )

    assert code == cli.ACCEPTED
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    environ = {envfile.VARIABLE: str(target)}
    loaded = envfile.load(environ)
    assert loaded is not None
    assert {name: environ[name] for name in loaded.names} == {
        "AIRA_ENVIRONMENT": "local",
        "AIRA_POSTGRES_HOST": "db.internal.example",
        "SSL_CERT_FILE": "/c",
    }
    rendered = _event(lines, "config_rendered")
    assert rendered["variables"] == ["AIRA_ENVIRONMENT", "AIRA_POSTGRES_HOST", "SSL_CERT_FILE"]
    assert rendered["count"] == 3
    assert rendered["config_source"] == "AIRA_CONFIG_YAML_B64"
    assert rendered["config_sha256"] == envfile.sha256_of(
        (LOCAL + "x_deploy:\n  host: h\nenv:\n  SSL_CERT_FILE: /c\n").encode()
    )
    assert rendered["env_file"] == str(target)
    assert rendered["env_file_sha256"] == loaded.sha256, "what a process states is what was written"
    assert rendered["env_file_changed"] is True
    assert rendered["process"] == "config"


def test_rendering_the_same_yaml_again_changes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "aira.env"
    environ = {"AIRA_CONFIG_YAML": LOCAL}
    _run(capsys, ["render", "--to", str(target)], environ)
    first = target.read_bytes()

    code, lines = _run(capsys, ["render", "--to", str(target)], environ)

    assert code == cli.ACCEPTED
    assert target.read_bytes() == first
    assert _event(lines, "config_rendered")["env_file_changed"] is False
    assert not list(tmp_path.glob(".aira.env.*")), "a temporary file was left behind"


def test_the_sources_are_read_in_the_ticket_s_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from_file = tmp_path / "installation.yaml"
    from_file.write_text("core:\n  currency: CHF\n")
    environ = {
        "AIRA_CONFIG_YAML_B64": _b64("core:\n  currency: USD\n"),
        "AIRA_CONFIG_YAML": "core:\n  currency: GBP\n",
    }
    target = tmp_path / "aira.env"

    _, lines = _run(capsys, ["render", "--to", str(target), "--from", str(from_file)], environ)
    assert "AIRA_CURRENCY=CHF" in target.read_text()
    ignored = _event(lines, "config_sources_ignored")
    assert ignored["variables"] == ["AIRA_CONFIG_YAML_B64", "AIRA_CONFIG_YAML"]

    _run(capsys, ["render", "--to", str(target)], environ)
    assert "AIRA_CURRENCY=USD" in target.read_text()

    _run(capsys, ["render", "--to", str(target)], {**environ, "AIRA_CONFIG_YAML_B64": " "})
    assert "AIRA_CURRENCY=GBP" in target.read_text(), "an empty variable counts as unset"


def test_base64_with_line_breaks_is_still_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`base64` without `-w0` wraps its output; the file is the same file."""
    encoded = _b64(LOCAL)
    wrapped = "\n".join(encoded[i : i + 20] for i in range(0, len(encoded), 20)) + "\n"
    target = tmp_path / "aira.env"

    code, _ = _run(capsys, ["render", "--to", str(target)], {"AIRA_CONFIG_YAML_B64": wrapped})

    assert code == cli.ACCEPTED
    assert envfile.parse(target.read_text())["AIRA_POSTGRES_HOST"] == "db.internal.example"


@pytest.mark.parametrize(
    ("environ", "said"),
    [
        ({}, "no configuration to render"),
        ({"AIRA_CONFIG_YAML_B64": "", "AIRA_CONFIG_YAML": ""}, "no configuration to render"),
        ({"AIRA_CONFIG_YAML_B64": "not base64 at all!"}, "not base64"),
        ({"AIRA_CONFIG_YAML_B64": base64.b64encode(b"\xff\xfe").decode()}, "not UTF-8"),
        ({"AIRA_CONFIG_YAML": "x_deploy:\n  host: h\nsecrets: prose\n"}, "sets no variable"),
        ({"AIRA_CONFIG_YAML": "postgres:\n  password: hunter2\n"}, "HashiCorp Vault"),
        ({"AIRA_CONFIG_YAML": "core: [unclosed\n"}, "does not parse at line"),
    ],
)
def test_a_refusal_writes_nothing_and_keeps_the_previous_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], environ: dict[str, str], said: str
) -> None:
    """The ticket's acceptance 2: a refused YAML leaves the last configuration in force."""
    target = tmp_path / "aira.env"
    target.write_text("AIRA_CURRENCY=EUR\n")

    code, lines = _run(capsys, ["render", "--to", str(target)], environ)

    assert code == cli.NOT_RENDERED
    assert target.read_text() == "AIRA_CURRENCY=EUR\n"
    refused = _event(lines, "config_refused")
    assert said in refused["error"]
    assert refused["hint"] == cli.UNCHANGED
    assert refused["level"] == "error"
    assert "hunter2" not in json.dumps(lines)


def test_a_file_that_would_not_read_back_is_not_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The writer and the reader disagreeing would be found by every service at once."""
    monkeypatch.setattr(cli, "parse", lambda text: {})
    target = tmp_path / "aira.env"

    code, lines = _run(capsys, ["render", "--to", str(target)], {"AIRA_CONFIG_YAML": LOCAL})

    assert code == cli.NOT_RENDERED
    assert not target.exists()
    assert "does not read back" in _event(lines, "config_refused")["error"]


def test_a_failed_write_leaves_the_previous_file_and_no_temporary_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "aira.env"
    target.write_text("AIRA_CURRENCY=EUR\n")

    def refuse(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cli.os, "replace", refuse)

    code, lines = _run(capsys, ["render", "--to", str(target)], {"AIRA_CONFIG_YAML": LOCAL})

    assert code == cli.NOT_RENDERED
    assert target.read_text() == "AIRA_CURRENCY=EUR\n"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["aira.env"]
    assert "No space left on device" in _event(lines, "config_refused")["error"]


def test_a_directory_that_is_not_there_is_said(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, lines = _run(
        capsys,
        ["render", "--to", str(tmp_path / "missing" / "aira.env")],
        {"AIRA_CONFIG_YAML": LOCAL},
    )
    assert code == cli.NOT_RENDERED
    assert "cannot be written" in _event(lines, "config_refused")["error"]


# ---------------------------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------------------------

#: A production configuration with a problem of its own and two values a sentence would quote.
PLAINTEXT = """
core:
  environment: production
  role_groups: global-admin=/corp/aira-admins
kafka:
  bootstrap_servers: broker-1.internal.example:9092
  security_protocol: PLAINTEXT
oidc:
  enabled: true
  issuer: http://sso.internal.example:8080/realms/corp
  audience: aira-gateway
privacy:
  controller: Example GmbH, Musterstrasse 1, 12345 Musterstadt
allowed:
  hosts: aira.example.com
"""


def test_a_finding_a_plane_owns_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The ticket's acceptance 3: production with PLAINTEXT Kafka is refused, by both planes, and
    the previous file stays."""
    target = tmp_path / "aira.env"
    target.write_text("AIRA_CURRENCY=EUR\n")

    code, lines = _run(
        capsys, ["render", "--to", str(target), "--check"], {"AIRA_CONFIG_YAML": PLAINTEXT}
    )

    assert code == cli.FINDING
    assert target.read_text() == "AIRA_CURRENCY=EUR\n"
    findings = [line for line in lines if line["event"] == "config_finding"]
    about_kafka = [f for f in findings if "AIRA_KAFKA_SECURITY_PROTOCOL" in f["settings"]]
    assert {finding["plane"] for finding in about_kafka} == {"gateway", "management"}
    checked = {line["plane"]: line["count"] for line in lines if line["event"] == "config_checked"}
    assert set(checked) == {"gateway", "management"} and all(checked.values())
    assert _event(lines, "config_refused")["hint"] == cli.UNCHANGED


def test_no_line_says_a_value(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The ticket's acceptance 8. The plaintext issuer is quoted by the sentence that refuses it,
    and the sentence is written with the variable's name where the address was."""
    code, lines = _run(capsys, ["check"], {"AIRA_CONFIG_YAML": PLAINTEXT})

    assert code == cli.FINDING
    written = json.dumps(lines)
    for value in render(parse_yaml(PLAINTEXT)).values():
        if planes.is_masked(value):
            assert value not in written, value
    for part in ("sso.internal.example", "broker-1.internal", "Musterstrasse", "/corp/aira"):
        assert part not in written, part
    issuer = [
        line
        for line in lines
        if line["event"] == "config_finding" and "AIRA_OIDC_ISSUER" in line["settings"]
    ]
    assert issuer and all("<AIRA_OIDC_ISSUER>" in line["detail"] for line in issuer), issuer


def test_a_credential_vault_supplies_is_said_and_not_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The integrated example is complete but for what a file must never hold."""
    target = tmp_path / "aira.env"
    code, lines = _run(
        capsys, ["render", "--to", str(target), "--from", str(INTEGRATED), "--check"], {}
    )

    assert code == cli.ACCEPTED, [line for line in lines if line["level"] == "error"]
    for_vault = [line for line in lines if line["event"] == "config_finding_for_vault"]
    assert for_vault and all(line["level"] == "info" for line in for_vault)
    assert {"AIRA_SECRET_KEY"} <= {name for line in for_vault for name in line["settings"]}
    assert target.is_file()


def test_a_plane_this_image_does_not_carry_is_said(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """In the gateway's image Management cannot be asked; the line says so, and `check` in
    Management's own image asks it."""
    monkeypatch.setattr(planes, "here", lambda: ("gateway",))

    code, lines = _run(capsys, ["check"], {"AIRA_CONFIG_YAML": LOCAL})

    assert code == cli.ACCEPTED
    absent = _event(lines, "config_plane_not_here")
    assert absent["plane"] == "management"
    assert absent["hint"].startswith("Management is not in this image")
    assert [line["plane"] for line in lines if line["event"] == "config_checked"] == ["gateway"]
    assert _event(lines, "config_accepted")["count"] == 2


def test_check_writes_nothing_whatever_it_finds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, lines = _run(capsys, ["check"], {"AIRA_CONFIG_YAML": LOCAL})
    assert code == cli.ACCEPTED
    assert list(tmp_path.iterdir()) == []
    code, lines = _run(capsys, ["check"], {})
    assert code == cli.NOT_RENDERED
    assert "writes nothing" in _event(lines, "config_refused")["hint"]


def test_the_probe_starts_clean_and_takes_the_values_as_a_process_takes_its_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A value an interpreter reads at its start changes no service — the file is loaded after it
    started — so it must not change the probe either: `PYTHONHOME` pointing nowhere would stop an
    interpreter that started with it. And the probe holds the rendered values and nothing of the
    environment it was started from."""
    answer = planes.ask("gateway", {"AIRA_ENVIRONMENT": "local", "PYTHONHOME": "/nowhere"})
    assert answer == {"ok": True, "problems": []}

    seen: dict[str, Any] = {}

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, '{"ok": true, "problems": []}', "")

    monkeypatch.setattr(planes.subprocess, "run", run)
    monkeypatch.setenv("AIRA_AMBIENT", "from the shell")
    planes.ask("gateway", {"AIRA_CURRENCY": "CHF"})

    assert seen["env"] == planes.PROBE_ENVIRONMENT
    assert json.loads(seen["input"]) == {"AIRA_CURRENCY": "CHF"}


def test_the_command_runs_as_the_image_runs_it(tmp_path: Path) -> None:
    """`python -m aira_common.config`, as the `config` service's command line names it."""
    target = tmp_path / "aira.env"
    result = subprocess.run(
        [sys.executable, "-m", "aira_common.config", "render", "--to", str(target)],
        env={"PATH": os.environ["PATH"], "AIRA_CONFIG_YAML_B64": _b64(LOCAL)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert envfile.parse(target.read_text())["AIRA_POSTGRES_HOST"] == "db.internal.example"
    assert _event(_lines(result.stdout), "config_rendered")["count"] == 2


def test_a_plane_that_cannot_build_its_settings_is_a_finding(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A probe that cannot even construct the settings has not accepted anything: a time zone the
    database does not know stops both planes at their start, so it stops the file here."""
    code, lines = _run(
        capsys,
        ["check"],
        {"AIRA_CONFIG_YAML": "core:\n  environment: local\n  time_zone: Mars/Olympus_Mons\n"},
    )

    assert code == cli.FINDING
    findings = [line for line in lines if line["event"] == "config_finding"]
    assert {finding["plane"] for finding in findings} == {"gateway", "management"}
    assert all("time_zone" in finding["detail"] for finding in findings), findings
    assert "Olympus" not in json.dumps(lines), "the value was written into a line"

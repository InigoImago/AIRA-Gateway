"""The console takes its settings from the installation's environment file too (`FRD-158` FR-9).

The console is nginx, not Python, so its reader of the file is `deploy/05-env-file.envsh` — awk and
`sh`, sourced by the image's entrypoint before `10-aira-runtime-config.envsh` writes
`runtime-config.js`. One grammar has two readers then, and the comparison is the test: every value
the Python loader reads is the value the console exports, byte for byte. What else it must do:

- take `AIRA_*` names only, and keep what the container was started with, even empty;
- evaluate nothing: `$(…)` in a value is text;
- refuse what the Python processes refuse, and a file it cannot read, stopping the container with
  the path — a console on its defaults sends browsers to the wrong identity provider;
- write the issuer from the file into `runtime-config.js` (the ticket's acceptance 6).

Run under this machine's `sh` and `awk`, and — where Docker is — under the BusyBox of the image the
console is built from, which is the one that runs it.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "libs" / "src"))

from aira_common import envfile  # noqa: E402

DEPLOY = ROOT / "management" / "frontend" / "deploy"
SCRIPT = DEPLOY / "05-env-file.envsh"
RUNTIME = DEPLOY / "10-runtime-config.envsh"
DOCKERFILE = ROOT / "management" / "frontend" / "Dockerfile"

#: What the grammar exists for, minus the line breaks the console leaves out by design.
VALUES = {
    "AIRA_OIDC_ISSUER": "https://sso.example.com/realms/aira",
    "AIRA_TRACE_URL": 'https://grafana.example/explore?left={"queries":[{"query":"{trace_id}"}]}',
    "AIRA_REGEX": r"\bACME-\d{8}\b;\bsk_[a-z]+\b",
    "AIRA_DOLLAR": "db$prod $$ ${HOME}",
    "AIRA_SUBSTITUTION": "$(touch /tmp/aira-pwned) `id`",
    "AIRA_QUOTES": 'it\'s "quoted"',
    "AIRA_TRAILING_BACKSLASH": "C:\\dir\\",
    "AIRA_SPACES": "  spaced # hash  ",
    "AIRA_EMPTY": "",
    "AIRA_UNICODE": "Köln — one\u2028two\x0cthree",
    "AIRA_EQUALS": "a=b=c",
}


def _file(tmp_path: Path, values: dict[str, str]) -> Path:
    path = tmp_path / "aira.env"
    path.write_text(envfile.text(values, header=["# rendered"]), encoding="utf-8")
    return path


#: Sources the script as the entrypoint does, then prints the environment NUL-separated, so a value
#: is read back exactly, whatever it holds. What the script says goes to stderr with its other
#: lines, so that it cannot run into the first variable.
_PROBE = '. "$1" >&2; env -0'


def _source(
    path: Path | str, environment: dict[str, str], shell: list[str] | None = None
) -> tuple[int, dict[str, str], str]:
    result = subprocess.run(  # noqa: S603 — this repository's script, under a known shell
        [*(shell or ["sh"]), "-c", _PROBE, "probe", str(SCRIPT)],
        env={"PATH": "/usr/bin:/bin", "AIRA_ENV_FILE": str(path), **environment},
        capture_output=True,
        timeout=60,
    )
    exported = dict(
        entry.decode().split("=", 1) for entry in result.stdout.split(b"\0") if b"=" in entry
    )
    return result.returncode, exported, result.stderr.decode()


@pytest.fixture(scope="module", autouse=True)
def _a_posix_shell_and_awk() -> None:
    if not shutil.which("sh") or not shutil.which("awk"):
        pytest.skip("no sh or awk on this machine")


def test_every_value_reads_as_the_python_processes_read_it(tmp_path: Path) -> None:
    path = _file(tmp_path, VALUES)
    code, exported, said = _source(path, {})

    assert code == 0, said
    python = envfile.parse(path.read_text(encoding="utf-8"))
    assert {name: exported.get(name) for name in VALUES} == python == VALUES
    assert not Path("/tmp/aira-pwned").exists(), "a value was evaluated"


def test_only_aira_names_and_never_over_the_environment(tmp_path: Path) -> None:
    path = _file(
        tmp_path,
        {
            "AIRA_OIDC_CLIENT_ID": "from-the-file",
            "AIRA_DNS_RESOLVER": "10.0.0.1",
            "AIRA_CSP_CONNECT_SRC": "https://elsewhere.example",
            "NGINX_ENTRYPOINT_QUIET_LOGS": "1",
            "SSL_CERT_FILE": "/etc/ssl/certs/ca.pem",
            "http_host": "evil.example",
        },
    )
    code, exported, said = _source(
        path, {"AIRA_DNS_RESOLVER": "127.0.0.11", "AIRA_CSP_CONNECT_SRC": ""}
    )

    assert code == 0, said
    assert exported["AIRA_OIDC_CLIENT_ID"] == "from-the-file"
    assert exported["AIRA_DNS_RESOLVER"] == "127.0.0.11", "the image's own value was replaced"
    assert exported["AIRA_CSP_CONNECT_SRC"] == "", "an empty value is an answer"
    for name in ("NGINX_ENTRYPOINT_QUIET_LOGS", "SSL_CERT_FILE", "http_host"):
        assert name not in exported, name
    assert "kept from the environment: AIRA_CSP_CONNECT_SRC AIRA_DNS_RESOLVER" in said
    assert "aira_env_" not in "".join(exported), "the script left its own variables behind"


def test_a_value_with_a_line_break_is_left_out_and_named(tmp_path: Path) -> None:
    path = _file(tmp_path, {"AIRA_REDACT_PATTERNS": "one\ntwo", "AIRA_OIDC_ISSUER": "https://a"})
    code, exported, said = _source(path, {})

    assert code == 0, said
    assert "AIRA_REDACT_PATTERNS" not in exported
    assert exported["AIRA_OIDC_ISSUER"] == "https://a"
    assert "not taken, a line break in the value: AIRA_REDACT_PATTERNS" in said


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("AIRA_A=1\nno equals sign\n", "line 2 is not NAME=value"),
        ("AIRA_A=1\nAIRA_A=2\n", "AIRA_A is set on line 1 and again on line 2"),
        ("export AIRA_A=1\n", "line 1 does not begin with a variable's name"),
    ],
)
def test_a_file_the_python_processes_refuse_stops_the_console(
    tmp_path: Path, text: str, said: str
) -> None:
    path = tmp_path / "aira.env"
    path.write_text(text)
    with pytest.raises(envfile.NotAnEnvFile):
        envfile.parse(text)

    code, exported, stderr = _source(path, {})

    assert code != 0
    assert said in stderr
    assert "does not start on its defaults" in stderr
    assert "AIRA_A" not in exported


def test_a_file_that_is_not_there_stops_the_console_with_its_path(tmp_path: Path) -> None:
    missing = tmp_path / "run" / "aira.env"
    code, _, said = _source(missing, {})
    assert code != 0
    assert f"AIRA_ENV_FILE names {missing}, which cannot be read" in said


def test_no_file_named_changes_nothing(tmp_path: Path) -> None:
    code, exported, said = _source("", {"AIRA_OIDC_ISSUER": "https://kept"})
    assert (code, said) == (0, "")
    assert exported["AIRA_OIDC_ISSUER"] == "https://kept"


def test_the_runtime_configuration_is_written_from_the_file(tmp_path: Path) -> None:
    """The ticket's acceptance 6: the issuer from the YAML in `runtime-config.js`, and the content
    policy derived from it, with no `AIRA_OIDC_ISSUER` in the container's environment."""
    path = _file(
        tmp_path,
        {"AIRA_OIDC_ISSUER": "https://sso.example.com/realms/aira", "AIRA_OIDC_CLIENT_ID": "web"},
    )
    page = tmp_path / "runtime-config.js"
    runtime = tmp_path / "10-runtime-config.envsh"
    runtime.write_text(
        RUNTIME.read_text().replace("/usr/share/nginx/html/runtime-config.js", str(page))
    )
    result = subprocess.run(  # noqa: S603
        ["sh", "-c", f'. "{SCRIPT}" && . "{runtime}" && printf %s "$AIRA_CSP_CONNECT_SRC"'],
        env={"PATH": "/usr/bin:/bin", "AIRA_ENV_FILE": str(path)},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )

    written = page.read_text()
    assert "issuer: 'https://sso.example.com/realms/aira'" in written
    assert "clientId: 'web'" in written
    assert result.stdout.endswith("'self' https://sso.example.com")


def test_the_image_sources_it_before_the_runtime_configuration() -> None:
    """The entrypoint runs `/docker-entrypoint.d` in `sort -V` order and ignores an `.envsh` that
    is not executable."""
    copied = re.findall(
        r"COPY \S+/deploy/(\S+\.envsh) /docker-entrypoint.d/(\S+)", DOCKERFILE.read_text()
    )
    targets = dict(copied)
    assert targets["05-env-file.envsh"] < targets["10-runtime-config.envsh"]
    mode = subprocess.run(
        ["git", "ls-files", "--stage", str(SCRIPT.relative_to(ROOT))],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert mode.startswith("100755") or (not mode and SCRIPT.stat().st_mode & 0o111), mode


def _console_base_image() -> str:
    match = re.search(r"^FROM (nginx:\S+) AS runtime", DOCKERFILE.read_text(), re.M)
    assert match, "the console's runtime stage is no longer an nginx image"
    return match.group(1)


@pytest.mark.skipif(shutil.which("docker") is None, reason="no Docker on this machine")
def test_the_image_s_own_busybox_reads_it_alike(tmp_path: Path) -> None:
    """`sh` and `awk` in the console's image are BusyBox's, which is what runs it."""
    _file(tmp_path, VALUES)
    result = subprocess.run(  # noqa: S603
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{tmp_path}:/t:ro",
            "-v",
            f"{SCRIPT}:/s.envsh:ro",
            "-e",
            "AIRA_ENV_FILE=/t/aira.env",
            "--entrypoint",
            "sh",
            _console_base_image(),
            "-c",
            ". /s.envsh >&2 && env -0",
        ],
        capture_output=True,
        timeout=180,
    )
    if result.returncode != 0 and b"Unable to find image" in result.stderr:
        pytest.skip("the console's base image is not available here")
    assert result.returncode == 0, result.stderr.decode()
    exported = dict(
        entry.decode().split("=", 1) for entry in result.stdout.split(b"\0") if b"=" in entry
    )
    assert {name: exported.get(name) for name in VALUES} == VALUES

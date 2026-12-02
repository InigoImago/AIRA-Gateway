"""A process loads the file `AIRA_ENV_FILE` names before anything reads its environment (`FRD-158`).

The file is the environment a deployment's `config` service rendered from the installation's YAML.
Three properties decide whether a process runs on the configuration somebody chose:

- **the environment the process was started with wins**, even where it is empty — that is how a
  deployment names Management's database over the gateway's, and how an image keeps saying which
  release it is;
- **a file that cannot be used stops the process**, with the path, instead of a start on defaults
  that would point a service at the wrong database without a word (`ADR-0007`);
- **nothing is applied from a file that is refused**, so a process never runs on half of one.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
import structlog

from aira_common import envfile


@pytest.fixture
def environ() -> Iterator[dict[str, str]]:
    """A process environment of the test's own: `load` writes into the mapping it is given."""
    yield {}


@pytest.fixture
def restored_environ() -> Iterator[None]:
    """`load_at_start` writes into `os.environ` itself, as it does in a process: put it back."""
    before = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(before)


def _file(tmp_path: Path, values: dict[str, str]) -> Path:
    path = tmp_path / "aira.env"
    path.write_text(envfile.text(values, header=["# rendered"]), encoding="utf-8")
    return path


@pytest.mark.parametrize("named", [None, "", "   "])
def test_no_file_named_is_no_file_loaded(environ: dict[str, str], named: str | None) -> None:
    if named is not None:
        environ[envfile.VARIABLE] = named
    before = dict(environ)

    assert envfile.load(environ) is None
    assert environ == before


def test_the_file_becomes_the_environment(tmp_path: Path, environ: dict[str, str]) -> None:
    path = _file(tmp_path, {"AIRA_POSTGRES_HOST": "db.example.com", "SSL_CERT_FILE": "/ca.pem"})
    environ[envfile.VARIABLE] = str(path)

    loaded = envfile.load(environ)

    assert environ["AIRA_POSTGRES_HOST"] == "db.example.com"
    assert environ["SSL_CERT_FILE"] == "/ca.pem"
    assert loaded is not None
    assert loaded.path == str(path)
    assert loaded.names == ("AIRA_POSTGRES_HOST", "SSL_CERT_FILE")
    assert loaded.overridden == ()
    assert loaded.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_environment_it_was_started_with_wins_and_is_listed(
    tmp_path: Path, environ: dict[str, str]
) -> None:
    """Management's own database over the one the file holds for both planes — the ticket's
    acceptance 5 — and an empty value is an answer, not a gap the file may fill."""
    path = _file(
        tmp_path,
        {
            "AIRA_POSTGRES_DB": "aira_gateway",
            "AIRA_CORS_ORIGINS": "https://elsewhere.example",
            "AIRA_LOG_LEVEL": "DEBUG",
        },
    )
    environ.update(
        {envfile.VARIABLE: str(path), "AIRA_POSTGRES_DB": "aira_mgmt", "AIRA_CORS_ORIGINS": ""}
    )

    loaded = envfile.load(environ)

    assert environ["AIRA_POSTGRES_DB"] == "aira_mgmt"
    assert environ["AIRA_CORS_ORIGINS"] == ""
    assert environ["AIRA_LOG_LEVEL"] == "DEBUG"
    assert loaded is not None
    assert loaded.overridden == ("AIRA_CORS_ORIGINS", "AIRA_POSTGRES_DB")  # in the file's order


def test_an_image_keeps_saying_which_release_it_is(tmp_path: Path, environ: dict[str, str]) -> None:
    path = _file(tmp_path, {"AIRA_BUILD_VERSION": "9.9.9", "AIRA_HEALTH_PORT": "1"})
    environ.update(
        {envfile.VARIABLE: str(path), "AIRA_BUILD_VERSION": "0.1.19", "AIRA_HEALTH_PORT": "8001"}
    )

    envfile.load(environ)

    assert (environ["AIRA_BUILD_VERSION"], environ["AIRA_HEALTH_PORT"]) == ("0.1.19", "8001")


def test_a_relative_path_is_stated_as_the_file_it_named(
    tmp_path: Path, environ: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _file(tmp_path, {"A": "1"})
    monkeypatch.chdir(tmp_path)
    environ[envfile.VARIABLE] = "aira.env"

    loaded = envfile.load(environ)

    assert loaded is not None
    assert loaded.path == str(tmp_path / "aira.env")


def _refused(environ: dict[str, str]) -> envfile.EnvFileUnusable:
    before = dict(environ)
    with pytest.raises(envfile.EnvFileUnusable) as refused:
        envfile.load(environ)
    assert environ == before, "a refused file applied part of itself"
    return refused.value


def test_a_missing_file_stops_the_process_and_names_the_path(
    tmp_path: Path, environ: dict[str, str]
) -> None:
    missing = tmp_path / "nowhere" / "aira.env"
    environ[envfile.VARIABLE] = str(missing)

    refusal = _refused(environ)

    assert refusal.path == str(missing)
    assert isinstance(refusal, SystemExit)
    assert str(missing) in str(refusal.code)
    assert "No such file or directory" in refusal.reason
    assert "does not start on its defaults" in str(refusal.code)


def test_a_directory_is_not_a_file(tmp_path: Path, environ: dict[str, str]) -> None:
    environ[envfile.VARIABLE] = str(tmp_path)
    assert "cannot be read" in _refused(environ).reason


def test_an_unreadable_file_is_refused(tmp_path: Path, environ: dict[str, str]) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads a file whatever its mode says")
    path = _file(tmp_path, {"A": "1"})
    path.chmod(0)
    environ[envfile.VARIABLE] = str(path)
    assert "Permission denied" in _refused(environ).reason


def test_a_file_larger_than_any_rendered_one_is_not_read(
    tmp_path: Path, environ: dict[str, str]
) -> None:
    path = tmp_path / "huge"
    path.write_bytes(b"A=" + b"x" * envfile.LARGEST_BYTES)
    environ[envfile.VARIABLE] = str(path)
    assert "larger than" in _refused(environ).reason


def test_a_file_that_is_not_utf8_is_refused(tmp_path: Path, environ: dict[str, str]) -> None:
    path = tmp_path / "latin1"
    path.write_bytes("A=Köln\n".encode("latin-1"))
    environ[envfile.VARIABLE] = str(path)
    assert "not UTF-8" in _refused(environ).reason


@pytest.mark.parametrize(
    "text",
    ["A=1\nnot a line\n", "A=1\nA=2\n", "A=1\nexport B=2\n"],
    ids=["no equals sign", "a name twice", "not a name"],
)
def test_a_file_render_would_not_write_applies_nothing(
    tmp_path: Path, environ: dict[str, str], text: str
) -> None:
    path = tmp_path / "aira.env"
    path.write_text(text)
    environ[envfile.VARIABLE] = str(path)
    refusal = _refused(environ)
    assert "line" in refusal.reason


def test_a_process_loads_once_and_says_what_it_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restored_environ: None
) -> None:
    path = _file(tmp_path, {"AIRA_LOAD_PROBE": "from the file"})
    monkeypatch.setenv(envfile.VARIABLE, str(path))

    first = envfile.load_at_start()
    second = envfile.load_at_start()

    assert os.environ["AIRA_LOAD_PROBE"] == "from the file"
    assert first is second is envfile.loaded()
    assert first is not None
    assert first.overridden == (), "the second call loaded again and read its own values as kept"


def test_a_process_that_cannot_use_its_file_says_so_in_a_line_and_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restored_environ: None
) -> None:
    missing = tmp_path / "aira.env"
    monkeypatch.setenv(envfile.VARIABLE, str(missing))

    with structlog.testing.capture_logs() as lines, pytest.raises(envfile.EnvFileUnusable):
        envfile.load_at_start()

    (line,) = [line for line in lines if line["event"] == "env_file_unusable"]
    assert line["log_level"] == "error"
    assert line["category"] == "lifecycle"
    assert line["env_file"] == str(missing)
    assert "cannot be read" in line["reason"]
    assert envfile.loaded() is None

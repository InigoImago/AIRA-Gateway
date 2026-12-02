"""What `render` writes is what every process reads, byte for byte (`FRD-158` FR-7, FR-8).

The environment file has one writer and three readers — every AIRA process, the healthcheck and the
console's nginx — and one grammar, `aira_common.envfile`'s. A reader that merely stripped quotes
would agree with any writer by construction, which is how a quoting defect passes its own test; so
the values here are the ones the grammar exists for, and the reader is the one the processes run.
"""

from __future__ import annotations

import pytest

from aira_common import envfile

#: Values the grammar has to carry unchanged, each the shape of something real: a redaction
#: pattern, a password-like host, a role map, a URL with a fragment, quotes, a trailing backslash,
#: line breaks — and the characters `str.splitlines` would cut a line at where no line ends.
AWKWARD = {
    "PROBE_REGEX": r"\bACME-\d{8}\b;\bsk_[a-z]+\b",
    "PROBE_DOLLAR": "db$prod",
    "PROBE_BRACED": "${HOME}",
    "PROBE_ROLES": "global-admin=/aira/a;it-security=/aira/b",
    "PROBE_URL": "https://example.com/a?b=1#frag",
    "PROBE_SPACES": "  a value with spaces # and a hash  ",
    "PROBE_QUOTE": "it's",
    "PROBE_DOUBLE": 'say "hi"',
    "PROBE_TRAILING_BACKSLASH": "C:\\dir\\",
    "PROBE_LINES": "one\ntwo",
    "PROBE_RETURN": "one\rtwo",
    "PROBE_EVERYTHING": 'it\'s $x and \\b and "q" and $$y\\',
    "PROBE_EMPTY": "",
    "PROBE_PLAIN": "eu,europe-west1",
    "PROBE_LINE_SEPARATOR": "one\u2028two",
    "PROBE_FORM_FEED": "one\x0ctwo\x0bthree\x1cfour\x85five",
    "PROBE_UNICODE": "Beispiel GmbH, Musterstraße 1, 12345 Köln",
    "PROBE_SUBSTITUTION": "$(touch /tmp/pwned) `id`",
    "lowercase_name": "kept as it is",
}


def test_what_is_written_reads_back_exactly() -> None:
    assert envfile.parse(envfile.text(AWKWARD)) == AWKWARD


def test_each_value_reads_back_through_the_line_it_is_written_as() -> None:
    for name, value in AWKWARD.items():
        assert envfile.read_env_value(envfile.env_value(value)) == value, name


def test_a_carriage_return_an_editor_added_is_not_part_of_the_value() -> None:
    windows = envfile.text({"A": "one", "B": "it's"}).replace("\n", "\r\n")
    assert envfile.parse(windows) == {"A": "one", "B": "it's"}


def test_the_same_values_are_the_same_bytes() -> None:
    """Sorted, with nothing in it that changes between two renders: the SHA-256 a process states
    identifies the configuration it ran on."""
    shuffled = dict(reversed(list(AWKWARD.items())))
    assert envfile.text(AWKWARD) == envfile.text(shuffled)


def test_comments_and_blank_lines_are_not_variables() -> None:
    assert envfile.parse("# a stamp\n\n   \n  # indented\nA=1\n") == {"A": "1"}


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("A=1\njust words\n", "line 2 is not NAME=value"),
        ("A=1\nexport B=2\n", "line 2 does not begin with a variable's name"),
        ("A=1\n1A=2\n", "line 2 does not begin with a variable's name"),
        ("A=1\nA B=2\n", "line 2 does not begin with a variable's name"),
        (" A=1\n", "line 1 does not begin with a variable's name"),
        ("A=1\nB=2\nA=3\n", "A is set on line 1 and again on line 3"),
    ],
)
def test_a_file_render_would_not_write_is_refused(text: str, said: str) -> None:
    with pytest.raises(envfile.NotAnEnvFile) as refused:
        envfile.parse(text)
    assert str(refused.value) == said


def test_a_refusal_names_the_line_and_never_what_is_on_it() -> None:
    secret_looking = "correct horse battery staple"
    with pytest.raises(envfile.NotAnEnvFile) as refused:
        envfile.parse(f"A=1\n{secret_looking}\n")
    assert secret_looking not in str(refused.value)
    assert "horse" not in str(refused.value)


def test_the_writer_writes_nothing_the_reader_would_refuse() -> None:
    with pytest.raises(ValueError, match="not a variable's name"):
        envfile.text({"NOT A NAME": "x"})
    with pytest.raises(ValueError, match="comment"):
        envfile.text({"A": "1"}, header=["not a comment"])


def test_the_header_is_written_as_given() -> None:
    written = envfile.text({"A": "1"}, header=["# one", "", "# two"])
    assert written == "# one\n\n# two\nA=1\n"

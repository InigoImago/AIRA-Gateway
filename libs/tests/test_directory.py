"""Searching Keycloak for groups and people (`FRD-209` §3).

Driven through a `MockTransport` rather than against a stand-in for the class: a double that is
more permissive than the thing it replaces is a trap this project has already fallen into, and the
whole value of this client is what it does with *Keycloak's* shapes — a group tree, a user list,
and a token endpoint that can fail in several ways.
"""

from __future__ import annotations

import httpx
import pytest

from aira_common.access import SubjectKind
from aira_common.directory import (
    LOOKUP_STEP,
    SEARCH_LIMIT,
    TOKEN_STEP,
    DirectoryUnavailable,
    KeycloakDirectory,
    checked_token_realm,
    directory_for,
)

TOKEN_PATH = "/realms/aira/protocol/openid-connect/token"
GROUPS_PATH = "/admin/realms/aira/groups"
USERS_PATH = "/admin/realms/aira/users"


def _directory(handler) -> KeycloakDirectory:
    transport = httpx.MockTransport(handler)
    return KeycloakDirectory(
        "https://keycloak.example",
        "aira",
        "aira-directory",
        "s3cret",
        client=httpx.Client(transport=transport),
    )


def _ok(groups: list[dict] | None = None, users: list[dict] | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json={"access_token": "admin-token"})
        if request.url.path == GROUPS_PATH:
            return httpx.Response(200, json=groups or [])
        if request.url.path == USERS_PATH:
            return httpx.Response(200, json=users or [])
        return httpx.Response(404)

    return handler


# ---- groups ------------------------------------------------------------------------------


def test_a_group_is_returned_by_its_path_because_that_is_what_a_grant_stores() -> None:
    entries = _directory(
        _ok(groups=[{"name": "kundenservice", "path": "/ai/kundenservice"}])
    ).search("kunden")

    assert entries[0].kind is SubjectKind.GROUP
    assert entries[0].id == "/ai/kundenservice"
    assert entries[0].label == "kundenservice"
    # Where it sits, so two groups of the same name in different branches are distinguishable.
    assert entries[0].detail == "/ai"


def test_a_nested_group_is_offered_as_well_as_its_parent() -> None:
    """Keycloak returns a tree; a grant names a leaf as readily as a parent, and only the caller
    knows which they mean."""
    entries = _directory(
        _ok(
            groups=[
                {
                    "name": "ai",
                    "path": "/ai",
                    "subGroups": [{"name": "kundenservice", "path": "/ai/kundenservice"}],
                }
            ]
        )
    ).search("ai")

    assert [entry.id for entry in entries] == ["/ai", "/ai/kundenservice"]


def test_a_top_level_group_reports_the_root_as_its_parent() -> None:
    entries = _directory(_ok(groups=[{"name": "ai", "path": "/ai"}])).search("ai")
    assert entries[0].detail == "/"


def test_a_group_row_with_no_path_is_skipped_rather_than_offered_as_a_broken_grant() -> None:
    entries = _directory(_ok(groups=[{"name": "odd"}, {"name": "ok", "path": "/ok"}])).search("ok")
    assert [entry.id for entry in entries] == ["/ok"]


def test_the_result_is_bounded() -> None:
    # A directory search is a picker, not a report: the answer to "too many" is a better term.
    many = [{"name": f"grp{i}", "path": f"/grp{i}"} for i in range(SEARCH_LIMIT * 3)]
    entries = _directory(_ok(groups=many)).search("grp")
    assert len([e for e in entries if e.kind is SubjectKind.GROUP]) == SEARCH_LIMIT


# ---- users -------------------------------------------------------------------------------


def test_a_person_is_returned_by_username_because_that_is_what_a_grant_stores() -> None:
    entries = _directory(
        _ok(users=[{"username": "ada", "firstName": "Ada", "lastName": "Lovelace"}])
    ).search("ada")

    assert entries[0].kind is SubjectKind.USER
    assert entries[0].id == "ada"
    assert entries[0].label == "Ada Lovelace"


def test_a_person_with_no_name_is_shown_by_username_rather_than_blank() -> None:
    entries = _directory(_ok(users=[{"username": "ada"}])).search("ada")
    assert entries[0].label == "ada"


def test_the_address_distinguishes_two_people_of_the_same_name() -> None:
    entries = _directory(
        _ok(users=[{"username": "ada", "firstName": "Ada", "email": "ada@example.org"}])
    ).search("ada")
    assert entries[0].detail == "ada@example.org"


def test_a_user_row_with_no_username_is_skipped() -> None:
    entries = _directory(_ok(users=[{"firstName": "Nameless"}, {"username": "ok"}])).search("na")
    assert [entry.id for entry in entries] == ["ok"]


def test_groups_come_first_because_granting_to_one_is_the_point() -> None:
    entries = _directory(
        _ok(groups=[{"name": "ada-team", "path": "/ada-team"}], users=[{"username": "ada"}])
    ).search("ada")

    assert [entry.kind for entry in entries] == [SubjectKind.GROUP, SubjectKind.USER]


# ---- what it sends -----------------------------------------------------------------------


def test_it_authenticates_as_a_service_account_not_as_the_reader() -> None:
    """A directory search asks on the reader's behalf; forwarding *their* token would make the
    results depend on what that individual can see in Keycloak, which is a different question."""
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            seen["grant"] = request.content.decode()
            return httpx.Response(200, json={"access_token": "admin-token"})
        seen[request.url.path] = request.headers.get("authorization")
        return httpx.Response(200, json=[])

    _directory(handler).search("kunden")

    assert "grant_type=client_credentials" in str(seen["grant"])
    assert seen[GROUPS_PATH] == "Bearer admin-token"


def test_it_never_writes() -> None:
    """AIRA does not create groups, does not add people to them, does not delete them."""
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json={"access_token": "t"})
        return httpx.Response(200, json=[])

    _directory(handler).search("anything")

    assert set(methods) <= {"POST", "GET"}
    # The one POST is the token exchange, not a write to the directory.
    assert methods.count("POST") == 1


# ---- when it cannot answer ---------------------------------------------------------------


def test_an_unreachable_provider_is_distinct_from_nothing_matching() -> None:
    """A console that showed an empty list for both would have somebody conclude a group does not
    exist when in fact nobody could look."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host")

    with pytest.raises(DirectoryUnavailable):
        _directory(handler).search("kunden")


def test_a_refused_token_is_unavailable_rather_than_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid_client"})

    with pytest.raises(DirectoryUnavailable):
        _directory(handler).search("kunden")


def test_a_token_response_with_no_token_is_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"not_a_token": True})

    with pytest.raises(DirectoryUnavailable):
        _directory(handler).search("kunden")


def test_the_failure_never_names_the_client() -> None:
    """The console shows this to whoever is granting access. The *fact* is what they need; the
    client id is not theirs to see."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="client aira-directory is misconfigured")

    with pytest.raises(DirectoryUnavailable) as caught:
        _directory(handler).search("kunden")

    assert "aira-directory" not in str(caught.value)
    assert "s3cret" not in str(caught.value)


def test_a_search_that_answers_with_the_wrong_shape_is_empty_not_a_crash() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json={"access_token": "t"})
        return httpx.Response(200, json={"unexpected": "object"})

    assert _directory(handler).search("kunden") == []


# ---- whether a group exists (`FRD-614` FR-4) -----------------------------------------------------

BY_PATH = "/admin/realms/aira/group-by-path"


def _by_path(status: int, body: object = None, asked: list[str] | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json={"access_token": "admin-token"})
        if request.url.path.startswith(BY_PATH):
            if asked is not None:
                asked.append(request.url.raw_path.decode())
            return httpx.Response(status, json=body)
        return httpx.Response(404)

    return handler


def test_a_group_exists_when_keycloak_returns_exactly_that_path() -> None:
    directory = _directory(_by_path(200, {"name": "controlling", "path": "/finance/controlling"}))
    assert directory.group_exists("/finance/controlling") is True


def test_a_group_keycloak_answers_404_for_does_not_exist() -> None:
    assert _directory(_by_path(404, {"error": "not found"})).group_exists("/finance/x") is False


def test_a_group_with_another_path_in_the_answer_is_not_the_one_asked_for() -> None:
    directory = _directory(_by_path(200, {"name": "x", "path": "/finance/other"}))
    assert directory.group_exists("/finance/controlling") is False


def test_a_refusal_to_look_is_not_a_no() -> None:
    """A client without `query-groups` gets a 403: nobody could check, which is not "absent"."""
    with pytest.raises(DirectoryUnavailable):
        _directory(_by_path(403)).group_exists("/finance/controlling")


def test_a_path_that_is_not_absolute_names_no_group_and_is_not_asked() -> None:
    asked: list[str] = []
    directory = _directory(_by_path(200, {"path": "finance"}, asked))
    assert directory.group_exists("finance") is False
    assert directory.group_exists("/") is False
    assert asked == []


def test_a_path_is_sent_escaped_and_whole() -> None:
    asked: list[str] = []
    _directory(_by_path(404, None, asked)).group_exists("/finance/über uns")
    assert asked == ["/admin/realms/aira/group-by-path/finance/%C3%BCber%20uns"]


# ---- a search is literal (`FRD-209`, found against a real Keycloak) ------------------------------


def test_a_wildcard_is_a_literal_and_asks_for_nothing_on_its_own() -> None:
    """Keycloak matches a search as a pattern: `%%` listed the whole directory."""
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return _ok(groups=[{"name": "every", "path": "/every"}])(request)

    directory = _directory(handler)
    assert directory.search("%%") == []
    assert directory.search("*a") == []
    assert asked == []


def test_a_wildcard_inside_a_search_is_dropped_before_it_is_sent() -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == GROUPS_PATH:
            sent.append(request.url.params["search"])
        return _ok()(request)

    _directory(handler).search("kunden%")
    assert sent == ["kunden"]


def test_a_parent_that_does_not_match_is_not_offered() -> None:
    """Keycloak returns the tree around a match. The parent is context, not a result."""
    entries = _directory(
        _ok(
            groups=[
                {
                    "name": "abteilungen",
                    "path": "/abteilungen",
                    "subGroups": [{"name": "kundendienst", "path": "/abteilungen/kundendienst"}],
                }
            ]
        )
    ).search("kundendienst")

    assert [entry.id for entry in entries] == ["/abteilungen/kundendienst"]


# ---- one person, exactly (`FRD-209` FR-4) --------------------------------------------------------


def _users_answering(rows: list[dict], sent: dict[str, str] | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json={"access_token": "admin-token"})
        if request.url.path == USERS_PATH:
            if sent is not None:
                sent.update(request.url.params)
            return httpx.Response(200, json=rows)
        return httpx.Response(404)

    return handler


def test_finding_a_person_asks_for_that_name_exactly_and_takes_only_that_row() -> None:
    """This decides which account a typed name is bound to. Keycloak's `username` filter is a
    substring match unless `exact=true`, and even then the row is compared again here — a grant
    attached to `adam` for somebody who typed `ada` is a grant to the wrong person."""
    sent: dict[str, str] = {}
    rows = [{"username": "adam"}, {"username": "Ada"}, {"username": "ada", "firstName": "Ada"}]

    found = _directory(_users_answering(rows, sent)).find_user(" ada ")

    assert found is not None
    assert (found.kind, found.id, found.label) == (SubjectKind.USER, "ada", "Ada")
    assert sent["username"] == "ada"
    assert sent["exact"] == "true"


def test_a_neighbouring_name_is_nobody() -> None:
    rows = [{"username": "adam"}, {"username": "Ada"}, {"username": "ada.lovelace"}]
    assert _directory(_users_answering(rows)).find_user("ada") is None


def test_a_blank_name_is_nobody_and_is_not_asked() -> None:
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json=[{"username": ""}])

    assert _directory(handler).find_user("   ") is None
    assert asked == []


# ---- what a group path may name ------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/a/../b", "/../../master/clients", "/./finance", "/finance/..", "/finance/."]
)
def test_a_path_with_a_dot_segment_names_no_group_and_is_not_asked(path: str) -> None:
    """An HTTP client resolves `.` and `..` before it sends, so `/../../master/clients` would carry
    the service account's token to `/admin/realms/master/clients` — an endpoint this lookup was
    never meant to reach. Keycloak emits no path with such a segment, so none can be a group.

    Every request is recorded, not only the ones aimed at `group-by-path`: the request this
    prevents is precisely one that arrives somewhere else."""
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        return _by_path(200, {"path": path})(request)

    assert _directory(handler).group_exists(path) is False
    assert sent == []


def test_a_dot_inside_a_name_is_still_a_name() -> None:
    asked: list[str] = []
    directory = _directory(_by_path(200, {"path": "/finance/v1.2..x"}, asked))

    assert directory.group_exists("/finance/v1.2..x") is True
    assert asked == ["/admin/realms/aira/group-by-path/finance/v1.2..x"]


# ---- connections ---------------------------------------------------------------------------------


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Client]:
    """Every client the directory opens for itself, answering from a stand-in Keycloak."""
    clients: list[httpx.Client] = []
    real = httpx.Client

    def recording(**kwargs: object) -> httpx.Client:
        client = real(
            transport=httpx.MockTransport(_ok(groups=[{"name": "kunden", "path": "/kunden"}]))
        )
        clients.append(client)
        return client

    monkeypatch.setattr("aira_common.directory.httpx.Client", recording)
    return clients


def test_a_client_it_opens_is_closed_when_the_lookup_is_done(opened: list[httpx.Client]) -> None:
    """Management builds a directory per request. A pool the instance kept open would outlive the
    only work it was created for, on every search and every grant to a new name."""
    directory = KeycloakDirectory("https://keycloak.example", "aira", "aira-directory", "s3cret")

    assert [entry.id for entry in directory.search("kunden")] == ["/kunden"]
    assert directory.find_user("nobody") is None

    assert len(opened) == 2
    assert all(client.is_closed for client in opened)


def test_an_injected_client_is_left_open_for_its_owner() -> None:
    client = httpx.Client(transport=httpx.MockTransport(_ok()))
    KeycloakDirectory("https://kc", "aira", "id", "secret", client=client).search("kunden")

    assert not client.is_closed


# ---- the members of a group, for a mail (`FRD-409`) ------------------------------------------


def _group_with(members: list[dict], *, path: str = "/aira-p-uc-admins") -> object:
    """A realm with one group at ``path``, holding ``members``."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json={"access_token": "admin-token"})
        if request.url.path == f"/admin/realms/aira/group-by-path{path}":
            return httpx.Response(200, json={"id": "g-1", "name": "admins", "path": path})
        if request.url.path == "/admin/realms/aira/groups/g-1/members":
            return httpx.Response(200, json=members)
        return httpx.Response(404)

    return handler


def test_a_groups_members_come_with_their_addresses() -> None:
    members = _directory(
        _group_with(
            [
                {"username": "ada", "email": "ada@example.com", "firstName": "Ada"},
                {"username": "bob", "email": "bob@example.com"},
            ]
        )
    ).group_members("/aira-p-uc-admins", 10)

    assert [(m.id, m.detail) for m in members] == [
        ("ada", "ada@example.com"),
        ("bob", "bob@example.com"),
    ]


def test_a_disabled_account_in_the_group_is_nobody_to_write_to() -> None:
    members = _directory(
        _group_with(
            [
                {"username": "ada", "email": "ada@example.com", "enabled": False},
                {"username": "bob", "email": "bob@example.com", "enabled": True},
            ]
        )
    ).group_members("/aira-p-uc-admins", 10)

    assert [m.id for m in members] == ["bob"]


def test_a_groups_members_are_asked_for_no_more_than_the_limit() -> None:
    asked: list[httpx.Request] = []
    rows = [{"username": f"u{i}", "email": f"u{i}@example.com"} for i in range(5)]
    handler = _group_with(rows)

    def recording(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return handler(request)  # type: ignore[operator]

    members = _directory(recording).group_members("/aira-p-uc-admins", 3)

    assert len(members) == 3
    listing = next(r for r in asked if r.url.path.endswith("/members"))
    assert listing.url.params["max"] == "3"


def test_no_such_group_has_no_members_and_a_refusal_is_not_an_empty_group() -> None:
    assert _directory(_group_with([], path="/other")).group_members("/aira-p-uc-admins", 5) == []

    def refusing(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json={"access_token": "admin-token"})
        return httpx.Response(403)

    with pytest.raises(DirectoryUnavailable):
        _directory(refusing).group_members("/aira-p-uc-admins", 5)


@pytest.mark.parametrize("path", ["", "/", "relative", "/a/../b"])
def test_a_path_that_names_no_group_is_answered_without_asking(path: str) -> None:
    def nobody(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"asked {request.url}")

    assert _directory(nobody).group_members(path, 5) == []


# ---- which settings make a directory -----------------------------------------------------------


def test_the_realm_is_the_issuers_and_the_server_its_own_address_unless_one_is_given() -> None:
    directory = directory_for("https://sso.example/realms/aira/", "", "aira-directory", "s3cret")
    assert directory is not None
    assert (directory._base, directory._realm) == ("https://sso.example", "aira")

    inside = directory_for(
        "https://sso.example/realms/aira", "http://keycloak:8080", "aira-directory", "s3cret"
    )
    assert inside is not None
    assert (inside._base, inside._realm) == ("http://keycloak:8080", "aira")


@pytest.mark.parametrize(
    ("issuer", "client_id", "secret"),
    [
        ("https://sso.example/realms/aira", "", "s3cret"),
        ("https://sso.example/realms/aira", "aira-directory", ""),
        ("https://sso.example/no-realm-here", "aira-directory", "s3cret"),
        ("", "aira-directory", "s3cret"),
    ],
)
def test_without_an_account_or_a_realm_there_is_no_directory(
    issuer: str, client_id: str, secret: str
) -> None:
    assert directory_for(issuer, "", client_id, secret) is None


def test_without_a_token_realm_the_account_is_its_realms_own() -> None:
    directory = directory_for("https://sso.example/realms/aira", "", "aira-directory", "s3cret")
    assert directory is not None
    assert directory._token_realm == "aira"


def test_the_token_realm_is_passed_through_and_the_realm_read_stays_the_issuers() -> None:
    directory = directory_for(
        "https://sso.example/realms/staging",
        "https://sso.example",
        "aira-directory-staging",
        "s3cret",
        token_realm="master",
    )
    assert directory is not None
    assert (directory._realm, directory._token_realm) == ("staging", "master")


# ---- an account that lives in another realm (`AIRA_DIRECTORY_TOKEN_REALM`) -----------------------
#
# Many installations keep their administrative service accounts in `master` and give them
# `view-users` and `query-groups` on a realm through `master`'s `<realm>-realm` client. Keycloak
# issues such an account's token in `master` and accepts it on `/admin/realms/<realm>/…`; the realm
# itself does not know the client and refuses it as `invalid_client`.

#: The one group and the one person of the realm below, which every lookup can find.
COMPLIANCE = "/aira-test-compliance"


def _master_account(asked: list[tuple[str, str]], *, account_in: str = "master"):
    """A Keycloak whose directory account exists in ``account_in`` only, and whose realm `aira`
    holds one group with one member. Every request is recorded as ``(method, path)``."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        asked.append((request.method, path))
        if path.endswith("/protocol/openid-connect/token"):
            if path == f"/realms/{account_in}/protocol/openid-connect/token":
                return httpx.Response(200, json={"access_token": "admin-token"})
            # A realm that does not hold the client refuses it, as Keycloak does.
            return httpx.Response(401, json={"error": "invalid_client"})
        if path == GROUPS_PATH:
            return httpx.Response(200, json=[{"name": COMPLIANCE[1:], "path": COMPLIANCE}])
        if path == USERS_PATH:
            return httpx.Response(200, json=[{"username": "ada", "email": "ada@example.com"}])
        if path == f"{BY_PATH}{COMPLIANCE}":
            return httpx.Response(200, json={"id": "g-1", "path": COMPLIANCE})
        if path == "/admin/realms/aira/groups/g-1/members":
            return httpx.Response(200, json=[{"username": "ada", "email": "ada@example.com"}])
        return httpx.Response(404)

    return handler


def _reading_aira(handler, *, token_realm: str = "") -> KeycloakDirectory:
    return KeycloakDirectory(
        "https://keycloak.example",
        "aira",
        "aira-directory",
        "s3cret",
        token_realm=token_realm,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def _every_lookup(directory: KeycloakDirectory) -> None:
    """Each of the four questions the two planes ask, answered from the realm read."""
    assert [entry.id for entry in directory.search("aira")] == [COMPLIANCE, "ada"]
    found = directory.find_user("ada")
    assert found is not None and found.detail == "ada@example.com"
    assert directory.group_exists(COMPLIANCE) is True
    assert [member.id for member in directory.group_members(COMPLIANCE, 5)] == ["ada"]


def test_an_account_kept_in_master_gets_its_token_there_and_reads_only_the_realm() -> None:
    asked: list[tuple[str, str]] = []

    _every_lookup(_reading_aira(_master_account(asked), token_realm="master"))

    tokens = [path for method, path in asked if method == "POST"]
    lookups = [path for method, path in asked if method == "GET"]
    assert tokens == ["/realms/master/protocol/openid-connect/token"] * 4
    assert lookups and all(path.startswith("/admin/realms/aira/") for path in lookups)
    assert not [path for path in lookups if path.startswith("/admin/realms/master")]


def test_without_a_token_realm_the_token_is_asked_of_the_realm_it_reads() -> None:
    """Unchanged for every installation that never sets it: the account is the realm's own."""
    asked: list[tuple[str, str]] = []

    _every_lookup(_reading_aira(_master_account(asked, account_in="aira")))

    assert {path for method, path in asked if method == "POST"} == {TOKEN_PATH}


def test_an_account_in_master_asked_for_its_token_in_the_realm_is_refused_and_says_where() -> None:
    """The defect the setting answers: the realm does not know the client. Nobody could look, which
    is not "nothing matched" — and the operator's line names the step, the realm and the status."""
    with pytest.raises(DirectoryUnavailable) as caught:
        _reading_aira(_master_account([])).search("aira")

    refused = caught.value
    assert (refused.step, refused.realm, refused.status) == (TOKEN_STEP, "aira", 401)
    assert "aira-directory" not in str(refused)


def test_a_refused_token_names_the_realm_it_was_asked_of() -> None:
    with pytest.raises(DirectoryUnavailable) as caught:
        _reading_aira(_master_account([], account_in="aira"), token_realm="master").search("aira")

    assert (caught.value.step, caught.value.realm, caught.value.status) == (
        TOKEN_STEP,
        "master",
        401,
    )


def test_a_lookup_refused_names_the_realm_read_and_its_status() -> None:
    """A `master` token holding no roles on the realm is a `403` on the lookup, not the token."""

    def no_roles(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/realms/master/protocol/openid-connect/token":
            return httpx.Response(200, json={"access_token": "admin-token"})
        return httpx.Response(403, json={"error": "unknown_error"})

    directory = _reading_aira(no_roles, token_realm="master")
    for ask in (
        lambda: directory.search("aira"),
        lambda: directory.find_user("ada"),
        lambda: directory.group_exists(COMPLIANCE),
        lambda: directory.group_members(COMPLIANCE, 5),
    ):
        with pytest.raises(DirectoryUnavailable) as caught:
            ask()
        assert (caught.value.step, caught.value.realm, caught.value.status) == (
            LOOKUP_STEP,
            "aira",
            403,
        )


def test_no_answer_at_all_has_no_status() -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host")

    with pytest.raises(DirectoryUnavailable) as caught:
        _reading_aira(unreachable, token_realm="master").search("aira")

    assert (caught.value.step, caught.value.realm, caught.value.status) == (
        TOKEN_STEP,
        "master",
        None,
    )


@pytest.mark.parametrize(
    "value",
    [
        "a/b",
        "..",
        ".",
        " .. ",
        "master/../staging",
        "master\\x",
        "master?x=1",
        "master#x",
        "mas%2Fter",
        "mas\tter",
        "mas\nter",
        "mas\x00ter",
        "mas\u00a0ter",
    ],
)
def test_a_token_realm_that_is_not_one_realms_name_is_refused(value: str) -> None:
    """It is written into the token endpoint's path, so each of these would carry the account's
    credential to another path than a realm's token endpoint, or put a control character into a
    request line. Refused when the directory is made, never when it is first asked."""
    with pytest.raises(ValueError, match="AIRA_DIRECTORY_TOKEN_REALM"):
        checked_token_realm(value)
    with pytest.raises(ValueError, match="AIRA_DIRECTORY_TOKEN_REALM"):
        KeycloakDirectory("https://kc", "aira", "id", "secret", token_realm=value)
    with pytest.raises(ValueError, match="AIRA_DIRECTORY_TOKEN_REALM"):
        directory_for("https://kc/realms/aira", "", "id", "secret", token_realm=value)


@pytest.mark.parametrize(
    "value", ["master", "corp-intern", "realm_2", "v1.2", "Geschäft", "Konzern Verwaltung"]
)
def test_a_realms_name_is_taken_as_it_is(value: str) -> None:
    """Whatever Keycloak lets a realm be called and a URL can carry: a dot inside a name, a letter
    outside ASCII and a space are sent escaped, and reach that realm's token endpoint."""
    assert checked_token_realm(value) == value
    assert (
        KeycloakDirectory("https://kc", "aira", "i", "s", token_realm=value)._token_realm == value
    )


@pytest.mark.parametrize(
    ("value", "taken"), [("", "aira"), ("   ", "aira"), (" master ", "master")]
)
def test_a_token_realm_is_read_without_the_space_around_it(value: str, taken: str) -> None:
    assert (
        KeycloakDirectory("https://kc", "aira", "i", "s", token_realm=value)._token_realm == taken
    )

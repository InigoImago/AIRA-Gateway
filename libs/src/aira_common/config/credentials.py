"""Which variables are credentials — for both planes, inside either plane's image (`FRD-158`).

`tools/credential_settings.py` answers this from the two settings classes themselves, and four
places act on its answer (`FRD-116`). The renderer now also runs inside an image, and an image
carries one plane: the gateway's cannot import Management's settings class, nor Management's the
gateway's. So the answer is written down here, and `tools/tests/test_one_list_of_credentials.py`
holds it to both classes in both directions — a credential added to either plane fails that test
until it is named here, and a name here that no class declares fails it too.

**Recognised by shape, and the list is what the shape cannot tell** (`LESSONS.md` §1): a name with
a credential's suffix is refused unless it is one of the settings that only *mention* credentials,
which :data:`NOT_CREDENTIALS` names.
"""

from __future__ import annotations

#: What a credential's name ends in. `_SECRET_KEY` is Django's signing key, which ends in neither
#: `_SECRET` nor `_API_KEY` and is the one credential every installation has.
#: `_SERVICE_ACCOUNT_JSON` is how a cloud service account's key is named when written from memory.
SUFFIXES = (
    "_API_KEY",
    "_PASSWORD",
    "_SECRET",
    "_SECRET_KEY",
    "_CREDENTIALS",
    "_TOKEN",
    "_SERVICE_ACCOUNT_JSON",
)

#: The two credentials that authenticate *to* Vault, so Vault cannot hold them: the AppRole's
#: secret-id, and the development token `ADR-0007` allows for `local`.
VAULT_CREDENTIALS = frozenset({"VAULT_SECRET_ID", "VAULT_TOKEN"})

#: Every setting either plane declares that holds a credential: what Vault holds.
CREDENTIALS = frozenset(
    {
        "AIRA_DIRECTORY_CLIENT_SECRET",
        "AIRA_FOUNDRY_API_KEY",
        "AIRA_GATEWAY_KAFKA_SASL_PASSWORD",
        "AIRA_GATEWAY_POSTGRES_PASSWORD",
        "AIRA_GOOGLE_API_KEY",
        "AIRA_KAFKA_SASL_PASSWORD",
        "AIRA_MANAGEMENT_KAFKA_SASL_PASSWORD",
        "AIRA_MANAGEMENT_POSTGRES_PASSWORD",
        "AIRA_POSTGRES_PASSWORD",
        "AIRA_PSEUDONYM_SECRET",
        "AIRA_REDIS_PASSWORD",
        "AIRA_REDIS_SENTINEL_PASSWORD",
        "AIRA_SECRET_KEY",
        "AIRA_SMTP_PASSWORD",
        "AIRA_VERTEX_API_KEY",
        "AIRA_VERTEX_CREDENTIALS",
        "AIRA_VERTEX_FEDERATION_CLIENT_SECRET",
    }
)

#: The settings whose name has a credential's shape and whose value is not one: a switch that only
#: *mentions* credentials.
NOT_CREDENTIALS = frozenset({"AIRA_CORS_ALLOW_CREDENTIALS"})


def is_credential(name: str) -> bool:
    """Whether a value under `name` must never be written into an environment file.

    A credential setting, a Vault credential, or a credential-shaped name that no setting declares.
    The last is refused rather than let through because it reads nothing: a key written under a
    misremembered name is still a key, in plaintext, in a file that is copied around.
    """
    if name in VAULT_CREDENTIALS or name in CREDENTIALS:
        return True
    return name.endswith(SUFFIXES) and name not in NOT_CREDENTIALS

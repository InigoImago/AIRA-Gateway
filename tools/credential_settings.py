"""Which settings are credentials — one answer, read off both planes' settings classes (`FRD-116`).

Four places act on that answer: what `vault_setup.py --from-env` copies into Vault, what
`config_render.py` refuses to write into a `.env`, what the showcase's `vault-init` provisions, and
what every config example lists under `secrets.in_vault`. A hand-written list in each is four lists
that disagree, and the disagreement is silent in both directions: a name no settings class reads is
a credential stored where nothing looks for it, and a real credential missing from the copy list is
left behind in plaintext by an operator who was told the copy was done.

**Recognised by shape, not remembered by name** (`LESSONS.md` §1): a setting whose name ends in a
credential suffix and whose value is text. The text condition is what keeps a switch such as
`AIRA_CORS_ALLOW_CREDENTIALS` — a boolean that only *mentions* credentials — out of Vault. The other
three places are checked against this module by `tools/tests/test_one_list_of_credentials.py`.

**And one written-down copy, for the images** (`FRD-158`). The renderer also runs inside an image,
which carries one plane and cannot import the other's settings class, so
`aira_common.config.credentials` writes the answer down — the suffixes and Vault's two are defined
there and imported here, and the same test holds its list to this module's, both ways.
"""

from __future__ import annotations

import types
import typing
from functools import cache

from aira_common.config.credentials import SUFFIXES, VAULT_CREDENTIALS

__all__ = ["SUFFIXES", "VAULT_CREDENTIALS", "credentials", "settings_names"]


def _is_text(annotation: object) -> bool:
    """Whether a settings field holds text — `str`, or an optional `str`."""
    if annotation is str:
        return True
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        return str in typing.get_args(annotation)
    return False


@cache
def _fields() -> dict[str, object]:
    """Every `AIRA_*` either plane declares, with the field's type. Imported, never parsed."""
    from aira_management.config.app_settings import ManagementSettings

    from aira_gateway.config import GatewaySettings

    found: dict[str, object] = {}
    for settings in (GatewaySettings, ManagementSettings):
        for name, field in settings.model_fields.items():
            found[f"AIRA_{name.upper()}"] = field.annotation
    return found


def settings_names() -> frozenset[str]:
    """Every `AIRA_*` name a settings class reads, on either plane."""
    return frozenset(_fields())


@cache
def credentials() -> frozenset[str]:
    """Every setting that carries a credential, on either plane: what Vault holds."""
    return frozenset(
        name
        for name, annotation in _fields().items()
        if name.endswith(SUFFIXES) and _is_text(annotation)
    )

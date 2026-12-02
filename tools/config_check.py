"""Would both planes start with this configuration? Asked before anything is deployed.

**Why this is a command and not a paragraph.** `tools/config_render.py --verify` answers a
different question — does the *deployment* use what the file says. This one asks whether the file
says anything the product would refuse: an environment that is not `local` turns on nine or so
hardening checks per plane (`ADR-0015`), and the first time most of them are met is when a
container exits during a maintenance window, with a message nobody was watching for.

Both answers come from the product's own code, in a subprocess with only the rendered environment
in it. A re-implementation of `unsafe_settings` would agree with itself and not with the service.

Two outcomes are deliberately kept apart:

- **A credential the file does not carry.** `config_render.FORBIDDEN` is the list of names the
  renderer *refuses* to write, because they belong in Vault (`FRD-116`). A refusal naming one of
  those is not a hole in the configuration — it is the configuration being right, and Vault having
  the other half. Reported, and not counted against the file.
- **Everything else.** A missing audience, a wildcard `ALLOWED_HOSTS`, `PLAINTEXT` Kafka, an
  unnamed global-admin group: these are the file's own, and the exit code is theirs.

Vault itself is a third answer. If the file declares `VAULT_ADDR`, the settings classes try to use
it and **fail closed** when they cannot — which is correct at boot and useful here, because it is
the same failure, found before the deployment instead of during it.

    make config-check CONFIG=config/my-installation.yaml
    uv run python tools/config_check.py config/my-installation.yaml
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import config_render

from aira_common.config import check as plane_check

ROOT = Path(__file__).resolve().parents[1]

#: Where each plane's code is in a checkout. The probe itself — what it imports, how it hands the
#: environment over, what it says — is `aira_common.config.check`'s, the same one an image runs as
#: `python -m aira_common.config check` (`FRD-158`); only a checkout needs the paths.
PLANES = {
    "gateway": [str(ROOT / "gateway" / "src"), str(ROOT / "libs" / "src")],
    "management": [str(ROOT / "management" / "backend" / "src"), str(ROOT / "libs" / "src")],
}


def _ask(plane: str, environment: dict[str, str]) -> dict[str, object]:
    # The rendered environment and nothing else: the probe starts with no configuration and takes
    # this one as a process takes its environment file. The working directory is the checkout's,
    # and the probe's `_env_file=None` keeps a developer's `.env` there out of the answer.
    return plane_check.ask(plane, environment, paths=PLANES[plane], cwd=str(ROOT))


#: Vault refusing is neither a pass nor the file's fault, so it gets an exit code of its own.
VAULT_UNAVAILABLE = 3


def check(config: Path, *, without_vault: bool = False) -> tuple[int, list[str]]:
    """`(exit code, lines to print)`.

    `1` — the file has problems of its own. `2` — it does not render. `3` — it declares a Vault
    this machine cannot use, so the question could not be asked; that is not the same as an answer,
    and reporting it as one would be the permissive stand-in this project keeps paying for.
    """
    lines: list[str] = []
    try:
        values = config_render.render(config_render.load(config))
    except config_render.ConfigError as exc:
        return 2, [f"error: {exc}"]

    address = values.get("VAULT_ADDR", "")
    if without_vault:
        values = {name: value for name, value in values.items() if not name.startswith("VAULT_")}

    lines.append(
        f"{config.name}: {len(values)} setting(s), environment "
        f"'{values.get('AIRA_ENVIRONMENT', 'local')}'"
        + (f", Vault at {address} ignored (--without-vault)" if without_vault and address else "")
    )
    own_problems = 0
    vault_refused: list[str] = []
    for plane in sorted(PLANES):
        answer = _ask(plane, values)
        if not answer.get("ok"):
            error = str(answer.get("error"))
            if "VaultUnavailable" in error or "Vault" in error and "secret-id" in error:
                vault_refused.append(f"  {plane}: {error}")
            else:
                own_problems += 1
                lines.append(f"  {plane}: could not be asked — {error}")
            continue
        problems = list(answer.get("problems") or [])
        if not problems:
            lines.append(f"  {plane}: accepts this configuration")
            continue
        # Split on the renderer's own credential list, so the two lists cannot drift apart.
        from_vault = [p for p in problems if any(name in p for name in config_render.FORBIDDEN)]
        theirs = [p for p in problems if p not in from_vault]
        own_problems += len(theirs)
        lines.append(f"  {plane}: {len(theirs)} to fix here, {len(from_vault)} for Vault")
        for problem in theirs:
            lines.append(f"    ! {problem}")
        for problem in from_vault:
            lines.append(f"    · {problem}")
    if vault_refused:
        lines.append("")
        lines.append(
            f"This file declares Vault at {address or '(unset)'}, and this machine cannot use it, "
            "so neither plane could be asked anything else. The same refusal would stop the "
            "deployment — which is why it is reported rather than treated as a pass:"
        )
        lines.extend(vault_refused)
        lines.append("")
        lines.append(
            "  Run this where the deployment's VAULT_SECRET_ID_FILE is readable, or pass "
            "--without-vault to check everything the file decides on its own."
        )
        return VAULT_UNAVAILABLE, lines

    if own_problems:
        marked = any(line.lstrip().startswith("·") for line in lines)
        lines.append("")
        lines.append(
            f"{own_problems} thing(s) this file has to answer for."
            + (
                " Lines marked `·` are credentials it deliberately does not carry — Vault "
                "supplies those, and they are not counted here."
                if marked
                else ""
            )
        )
    return (1 if own_problems else 0), lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("config", type=Path, help="a config/*.yaml to check")
    parser.add_argument(
        "--without-vault",
        action="store_true",
        help="drop every VAULT_* setting first, to check what the file decides on its own",
    )
    args = parser.parse_args(argv)
    code, lines = check(args.config, without_vault=args.without_vault)
    for line in lines:
        print(line, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

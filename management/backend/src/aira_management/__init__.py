"""AIRA Management & Monitoring backend (Django + DRF).

Which release this is, the image says (`aira_common.build`): the version lives in the release's tag,
never in the code.

**The environment file is loaded here, before any module of Management** (`FRD-158`). A package's
`__init__` runs before every module in it, so every process this image starts — the API under
uvicorn, the relay, a migration, any `manage.py` command — has loaded `AIRA_ENV_FILE` before
Django reads its settings, and no entry point added later can come first.
"""

from aira_common.envfile import load_at_start

load_at_start()

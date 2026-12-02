"""AIRA Gateway API — the data plane.

Which release this is, the image says (`aira_common.build`): the version lives in the release's tag,
never in the code.

**The environment file is loaded here, before any module of the gateway** (`FRD-158`). A package's
`__init__` runs before every module in it, so every process this image starts — the API, the
consumer, the retention sweep, the migrations, the CLI — has loaded `AIRA_ENV_FILE` before anything
reads the environment, and no entry point added later can come first.
"""

from aira_common.envfile import load_at_start

load_at_start()

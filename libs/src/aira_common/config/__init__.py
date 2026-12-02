"""Configuration: how a process reads its settings, and how an installation's YAML becomes them.

settings      the settings every service's class builds on, Vault ranked above the environment
credentials   which variables are credentials, for both planes, so that neither image needs the
              other's settings class to know
installation  an installation's YAML as the environment both planes read (`FRD-158`)
check         each plane's own start-up check, asked about a rendered environment
cli           ``python -m aira_common.config render | check``, the one-shot `config` service

The settings are re-exported here, so ``from aira_common.config import BaseAiraSettings`` reads as
it always has. A test that replaces a name the settings module looks up — ``load_secrets`` —
replaces it in :mod:`aira_common.config.settings`, which is where it is looked up.
"""

from aira_common.config.settings import PLANE_CREDENTIALS, BaseAiraSettings, VaultSource

__all__ = ["PLANE_CREDENTIALS", "BaseAiraSettings", "VaultSource"]

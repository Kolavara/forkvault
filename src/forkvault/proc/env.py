"""Scrubbed child environment (ARCHITECTURE §10 *Canaries*, §6.3 proxy variables).

The child receives only:
* ``commands.env.passthrough`` variables from the parent (a passthrough value that is a known
  secret becomes its canary; one matching a secret pattern is dropped);
* every known secret name, set to its canary (when ``scrub_secrets``);
* proxy variables pointing at the loopback staging proxy, with ``NO_PROXY`` cleared;
* base-URL overrides (``VAR=<proxy base URL for upstream>``) requested for this spawn.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Final, Protocol

from forkvault.core.errors import ConfigError
from forkvault.policy.schema import CommandEnvCfg
from forkvault.shield.scanner import Shield

WINDOWS: Final = os.name == "nt"
PROXY_VARS: Final = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
_VAR_NAME: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class Endpoint(Protocol):
    @property
    def proxy_url(self) -> str: ...

    def base_url(self, upstream: str) -> str: ...


def _key(name: str) -> str:
    return name.upper() if WINDOWS else name


def _set(env: dict[str, str], name: str, value: str) -> None:
    env[_key(name)] = value
    if not WINDOWS and name.upper() != name.lower():
        env[name.lower()] = value  # curl and others only read lowercase *_proxy on POSIX


def build_env(
    *,
    parent: Mapping[str, str],
    cfg: CommandEnvCfg,
    shield: Shield,
    endpoint: Endpoint,
    base_urls: Mapping[str, str],
) -> dict[str, str]:
    wanted = {_key(n) for n in cfg.passthrough}
    by_known_value = {s.value: s for s in shield.known}
    env: dict[str, str] = {}
    for name, value in sorted(parent.items()):
        if _key(name) not in wanted:
            continue
        if cfg.scrub_secrets and value in by_known_value:
            env[_key(name)] = by_known_value[value].canary
        elif cfg.scrub_secrets and shield.scan_text(value, f"env:{name}", canaries=False):
            continue  # secret-looking value with no known canary: scrubbed
        else:
            env[_key(name)] = value
    if cfg.scrub_secrets:
        for secret in shield.known:
            env[_key(secret.name)] = secret.canary
    for var in PROXY_VARS:
        _set(env, var, endpoint.proxy_url)
    _set(env, "NO_PROXY", "")
    for var, upstream in sorted(base_urls.items()):
        if not _VAR_NAME.match(var):
            raise ConfigError("invalid base-URL variable name", context={"name": var})
        env[_key(var)] = endpoint.base_url(upstream)
    return env

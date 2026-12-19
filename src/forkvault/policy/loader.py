"""Load and validate ``forkvault.yaml`` into :class:`Policy` (fail closed on any defect)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from forkvault.core.errors import ConfigError
from forkvault.core.hashing import TAG_POLICY, hash_obj
from forkvault.policy.schema import Policy

POLICY_FILENAME = "forkvault.yaml"


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of silently overwriting."""


def _construct_mapping(loader: _StrictLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    seen: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key {key!r}", key_node.start_mark
            )
        seen.add(key)
    return loader.construct_mapping(node)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


@dataclass(frozen=True)
class LoadedPolicy:
    policy: Policy
    digest: str
    source: Path | None


def policy_digest(policy: Policy) -> str:
    """Hash of the normalized policy; recorded on every decision and run."""
    return hash_obj(TAG_POLICY, policy.model_dump(mode="json"))


def _format_errors(exc: ValidationError) -> list[str]:
    return [".".join(str(p) for p in err["loc"]) + ": " + err["msg"] for err in exc.errors()]


def parse_policy(data: object, source: Path | None = None) -> LoadedPolicy:
    if not isinstance(data, dict):
        raise ConfigError("policy document must be a mapping", context={"source": str(source)})
    try:
        policy = Policy.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(
            "invalid policy", code="FV-CFG-002", context={"errors": _format_errors(exc)}
        ) from exc
    return LoadedPolicy(policy=policy, digest=policy_digest(policy), source=source)


def load_policy_text(text: str, source: Path | None = None) -> LoadedPolicy:
    try:
        data = yaml.load(text, Loader=_StrictLoader)  # noqa: S506 - _StrictLoader is a SafeLoader
    except yaml.YAMLError as exc:
        raise ConfigError("unparseable policy YAML", code="FV-CFG-003") from exc
    return parse_policy(data, source)


def load_policy(path: Path) -> LoadedPolicy:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError("cannot read policy file", context={"path": path.name}) from exc
    return load_policy_text(text, path)


def default_policy() -> LoadedPolicy:
    return parse_policy({"version": 1})

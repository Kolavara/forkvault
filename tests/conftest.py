"""Shared fixtures. Network is limited to loopback (CLAUDE.md invariant 10)."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import pytest_socket

from forkvault.core.vault import Vault
from fvtest import BASE_POLICY, Project, build_project, new_vault, tree_hashes


@pytest.fixture(autouse=True)
def _loopback_only() -> Iterator[None]:
    pytest_socket.socket_allow_hosts(["127.0.0.1", "::1", "localhost"], allow_unix_socket=True)
    yield
    pytest_socket.enable_socket()


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    live_requested = "live" in (config.getoption("-m") or "")
    if "live" in collection_path.parts and not (
        live_requested and os.environ.get("FORKVAULT_LIVE") == "1"
    ):
        return True
    return None


@pytest.fixture
def project_factory(tmp_path: Path) -> Callable[..., Project]:
    counter = iter(range(1000))

    def make(policy_text: str = BASE_POLICY, *, with_db: bool = True) -> Project:
        return build_project(tmp_path / f"proj{next(counter)}", policy_text, with_db=with_db)

    return make


@pytest.fixture
def project(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Project]:
    """A project whose live tree and live DB must be byte-identical at teardown (I-09),
    unless the test is marked ``commits``."""
    proj = build_project(tmp_path / "proj")
    before = tree_hashes(proj.root)
    yield proj
    if request.node.get_closest_marker("commits") is None:
        assert tree_hashes(proj.root) == before, "live world mutated without a commit"


@pytest.fixture
def vault(project: Project) -> Vault:
    return new_vault(project)

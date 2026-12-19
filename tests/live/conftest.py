"""Live tests only (``-m live`` + ``FORKVAULT_LIVE=1``): the model API needs real network.

This overrides the root ``_loopback_only`` guard for ``tests/live/`` alone. ForkVault's own egress
still goes through the gate; only the SDK's model channel (an ``llm.call`` step) leaves loopback.
"""

from __future__ import annotations

import pytest
import pytest_socket


@pytest.fixture(autouse=True)
def _loopback_only() -> None:
    pytest_socket.enable_socket()

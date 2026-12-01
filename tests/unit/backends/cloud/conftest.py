"""Fixtures for the cloud backend tests: a fake oned, and the backend open on it."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest

from intercede import registry
from intercede._backends.cloud import CloudBackend
from intercede.auth import APIKey, StaticCredentials

from ._fake_one import KEY, SECRET, FakeOne, serving


@pytest.fixture
def one() -> FakeOne:
    return FakeOne()


@pytest.fixture
def endpoint(one: FakeOne) -> Iterator[str]:
    with serving(one) as url:
        yield url


@pytest.fixture
def config(endpoint: str) -> dict[str, Any]:
    return {
        "kind": "cloud",
        "endpoint": endpoint,
        "driver": "opennebula",
        "vm_image": "name:alma9",
        "vm_flavor": "name:small",
        "vm_networks": ["name:public"],
    }


@pytest.fixture
async def cloud(config: dict[str, Any]) -> AsyncIterator[CloudBackend]:
    credentials = StaticCredentials([APIKey(key=KEY, secret=SECRET)])
    async with registry.get_backend(config, credentials) as backend:
        yield backend  # type: ignore[misc]

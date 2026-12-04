# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Fixtures shared by the API route tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient


@pytest.fixture
def api(fastapi_app: FastAPI, acting: dict[str, str]) -> TestClient:
    """A client on the real app, signed in as the module's ``acting`` fixture says."""
    from fastapi.testclient import TestClient

    return TestClient(fastapi_app)

"""Smoke tests for the package layout."""

import importlib

import pytest

import veil

SUBPACKAGES = [
    "veil.domain",
    "veil.ports",
    "veil.adapters",
    "veil.agent",
    "veil.gate",
    "veil.gate.detectors",
    "veil.router",
    "veil.eval",
    "veil.eval.metrics",
]


def test_version_comes_from_package_metadata() -> None:
    assert veil.__version__ == "0.1.0"


@pytest.mark.parametrize("name", SUBPACKAGES)
def test_subpackage_is_importable(name: str) -> None:
    assert importlib.import_module(name).__name__ == name

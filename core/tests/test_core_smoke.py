"""Smoke test: the shared core package imports."""

import core


def test_core_imports() -> None:
    assert core.__name__ == "core"

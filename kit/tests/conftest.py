"""Option to rewrite the kit's template snapshots after an intended template change."""

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add `--update-snapshots`."""
    parser.addoption(
        "--update-snapshots",
        action="store_true",
        default=False,
        help="rewrite kit/tests/snapshots/ from the current templates instead of comparing",
    )

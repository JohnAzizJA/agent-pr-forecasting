"""The shared train / validation / test splits. Every model evaluates on these and makes none of its own.

Three splits, each asking a different question:
- `time_split`: train on older PRs, validate and test on newer ones. Can a model predict the future
  from the past?
- `repository_split`: whole repositories held out. Does it work on a project it has never seen?
- `agent_splits`: each agent held out in turn. Does it work on an agent it has never seen?

Splits read only `pr_id`, `repo_id`, `agent` and `created_at` from the base table. They never read a
label, an outcome or a flag such as `force_pushed`, and they cover every base-table PR (force-pushed
ones too), so each PR has the same part in every model. A split assigns PR ids; each model joins its own
rows (files, hunks, comments) to those ids, so all rows of one PR are always on the same side. Nothing is
random within a repository's timeline: the time split cuts at fixed dates, and the repository split moves
whole repositories.

`uv run python -m core.splits` records split sizes and PRs per agent in
`DATA_DIR/interim/splits_summary.json`.
"""

import hashlib
import json
import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

from core import base_table
from core.config import (
    REPOSITORY_SPLIT_TEST_SHARE,
    REPOSITORY_SPLIT_VALIDATION_SHARE,
    SEED,
    TIME_SPLIT_TEST_START,
    TIME_SPLIT_VALIDATION_START,
    interim_paths,
    load_settings,
)

logger = logging.getLogger(__name__)

TRAIN, VALIDATION, TEST = "train", "validation", "test"
PARTS = (TRAIN, VALIDATION, TEST)
COLUMNS = ("pr_id", "repo_id", "agent", "created_at")
TIME_SPLIT_QUANTILES = (0.70, 0.85)
"""The `created_at` quantiles the time split's fixed dates were chosen at (train / validation / test)."""


@dataclass(frozen=True)
class Split:
    """One split: its name (for `core.tracking`) and the PR ids in each part."""

    name: str
    train: frozenset[int]
    validation: frozenset[int]
    test: frozenset[int]

    def part(self, name: str) -> frozenset[int]:
        """The PR ids of one part: `train`, `validation` or `test`."""
        if name not in PARTS:
            raise ValueError(f"unknown part {name!r}; use one of {PARTS}")
        return getattr(self, name)

    def frame(self) -> pd.DataFrame:
        """One row per PR id with its part (`pr_id`, `part`), for joining a model's own rows."""
        return pd.DataFrame(
            [(pr_id, name) for name in PARTS for pr_id in sorted(self.part(name))],
            columns=["pr_id", "part"],
        )


def time_split(
    prs: pd.DataFrame,
    validation_start: date = TIME_SPLIT_VALIDATION_START,
    test_start: date = TIME_SPLIT_TEST_START,
) -> Split:
    """Split by when each PR was created, at two fixed dates.

    PRs created before `validation_start` (00:00 UTC) are train, those from `validation_start` up to
    `test_start` are validation, and those from `test_start` on are test. A PR created exactly at a
    boundary goes to the later part. The defaults are the dates fixed in `core.config`.
    """
    frame = _prepare(prs)
    if validation_start >= test_start:
        raise ValueError(f"validation_start {validation_start} must be before test_start {test_start}")
    created = frame["created_at"]
    parts = (
        pd.Series(TRAIN, index=frame.index)
        .mask(created >= _midnight(validation_start), VALIDATION)
        .mask(created >= _midnight(test_start), TEST)
    )
    return _split("time", frame["pr_id"], parts)


def repository_split(
    prs: pd.DataFrame,
    seed: int = SEED,
    validation_share: float = REPOSITORY_SPLIT_VALIDATION_SHARE,
    test_share: float = REPOSITORY_SPLIT_TEST_SHARE,
) -> Split:
    """Hold out whole repositories: about 20% for test, 15% for validation, the other 65% train.

    Each repository's part depends only on its own `repo_id` and the seed: SHA-256 of
    `"{seed}:{repo_id}"` is mapped to a number in [0, 1); below `test_share` is test, below
    `test_share + validation_share` is validation, the rest train. So a repository is never in two parts,
    and it gets the same part on any machine, in any row order, and in any subset of PRs. The shares are
    of repositories, not PRs (repositories differ a lot in size), and only approximate: each repository
    is placed on its own, not counted out.

    Still compute splits on all base-table PRs (`load_base_prs`) and join a model's rows to them, so
    every model reports the same split sizes.
    """
    frame = _prepare(prs)
    if min(validation_share, test_share) < 0 or validation_share + test_share >= 1:
        raise ValueError("validation_share and test_share must be non-negative and sum to less than 1")
    part_of_repo = {
        repo: _repository_part(_position(repo, seed), validation_share, test_share)
        for repo in frame["repo_id"].unique().tolist()
    }
    return _split("repository", frame["pr_id"], frame["repo_id"].map(part_of_repo))


def agent_splits(prs: pd.DataFrame, validation_start: date = TIME_SPLIT_TEST_START) -> Iterator[Split]:
    """Hold out each agent in turn, in alphabetical order: one split per agent, named `agent:<agent>`.

    In each split, every PR of the held-out agent is test. The PRs of all other agents are split by
    time: those created on or after `validation_start` (default: the time split's second date,
    `TIME_SPLIT_TEST_START`) are validation, the rest train.

    Why validation works this way: there are only six agents, so holding out a second agent for
    validation would take a big share of the training data, and the result would depend on which agent
    was picked. The newest PRs of the training agents are the next best thing: like the test set, they
    are data the model did not learn from. Reusing the fixed date from `core.config` adds no new number
    to choose, uses no labels, and gives every agent's split the same rule. Nothing from the held-out
    agent is used for training, tuning or calibration.

    This split tests generalisation to a new agent, not time order: the held-out agent's test PRs cover
    the whole timeline, so train holds other agents' PRs created after many of them. History features
    must still use only earlier PRs (`created_at` before the PR's own), whatever part those PRs are in.
    """
    frame = _prepare(prs)
    later = frame["created_at"] >= _midnight(validation_start)
    return (_agent_split(frame, agent, later) for agent in sorted(frame["agent"].unique().tolist()))


def time_cutoffs(prs: pd.DataFrame, quantiles: Iterable[float] = TIME_SPLIT_QUANTILES) -> list[date]:
    """The day boundaries (00:00 UTC) closest to the given quantiles of `created_at`.

    This is how the fixed `TIME_SPLIT_*` dates in `core.config` were chosen. Running it again shows
    whether new data has moved the 70/15/15 points away from them; it never changes them.
    """
    created = _prepare(prs)["created_at"]
    cutoffs = []
    for quantile in quantiles:
        floor = created.quantile(quantile).date()
        candidates = (floor, floor + timedelta(days=1))
        cutoffs.append(min(candidates, key=lambda day: abs(_share_before(created, day) - quantile)))
    return cutoffs


def summarize(prs: pd.DataFrame, splits: Iterable[Split]) -> dict[str, dict[str, Any]]:
    """Label-free size of each part of each split: PRs, share of PRs, repositories, PRs per agent, dates."""
    frame = _prepare(prs)
    return {split.name: _summarize_split(frame, split) for split in splits}


def load_base_prs(table: Path) -> pd.DataFrame:
    """The split columns of every base-table PR, force-pushed ones included, read through DuckDB."""
    if not table.is_file():
        raise FileNotFoundError(f"{table} is missing. Build it first: uv run python -m core.base_table")
    with duckdb.connect() as con:
        base_table.register(con, table, include_force_pushed=True)
        return con.execute(f"SELECT {', '.join(COLUMNS)} FROM {base_table.TABLE_NAME} ORDER BY pr_id").df()


def main() -> None:
    """Compute every split on the base table and save their sizes to `DATA_DIR/interim/`."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = load_settings()
    paths = interim_paths(settings.data_dir)
    prs = load_base_prs(paths.base_table)
    splits = [time_split(prs), repository_split(prs), *agent_splits(prs)]
    summary = {
        "data_revision": settings.aidev_revision,
        "base_table": paths.base_table.name,
        "base_table_prs": len(prs),
        "parameters": {
            "seed": SEED,
            "time_split_validation_start": TIME_SPLIT_VALIDATION_START.isoformat(),
            "time_split_test_start": TIME_SPLIT_TEST_START.isoformat(),
            "time_cutoffs_recomputed": [day.isoformat() for day in time_cutoffs(prs)],
            "repository_split_validation_share": REPOSITORY_SPLIT_VALIDATION_SHARE,
            "repository_split_test_share": REPOSITORY_SPLIT_TEST_SHARE,
        },
        "splits": summarize(prs, splits),
    }
    paths.splits_summary.parent.mkdir(parents=True, exist_ok=True)
    paths.splits_summary.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    for name, parts in summary["splits"].items():
        for part, numbers in parts.items():
            logger.info(
                "%-22s %-10s %8d PRs  %6.2f%%  %6d repos",
                name,
                part,
                numbers["prs"],
                100 * numbers["share_of_prs"],
                numbers["repositories"],
            )
    logger.info("Saved %s", paths.splits_summary)


def _prepare(prs: pd.DataFrame) -> pd.DataFrame:
    """The split columns, checked: present, no missing values, one row per PR; `created_at` as naive UTC."""
    missing = [column for column in COLUMNS if column not in prs.columns]
    if missing:
        raise ValueError(f"missing columns: {missing}; splits need {list(COLUMNS)}")
    frame = prs.loc[:, list(COLUMNS)].copy()
    empty = [column for column in COLUMNS if frame[column].isna().any()]
    if empty:
        raise ValueError(f"missing values in {empty}; every PR needs an id, repository, agent and time")
    if frame["pr_id"].duplicated().any():
        raise ValueError("pr_id is not unique; splits need one row per PR")
    created = pd.to_datetime(frame["created_at"])
    if created.dt.tz is not None:
        created = created.dt.tz_convert("UTC").dt.tz_localize(None)
    frame["created_at"] = created
    return frame


def _agent_split(frame: pd.DataFrame, agent: str, later: pd.Series) -> Split:
    """One held-out-agent split: the agent's PRs are test, the others' later PRs validation."""
    parts = pd.Series(TRAIN, index=frame.index).mask(later, VALIDATION).mask(frame["agent"] == agent, TEST)
    return _split(f"agent:{agent}", frame["pr_id"], parts)


def _split(name: str, pr_ids: pd.Series, parts: pd.Series) -> Split:
    """A `Split` from each PR's part."""
    ids = {part: frozenset(int(pr_id) for pr_id in pr_ids[parts == part]) for part in PARTS}
    return Split(name=name, train=ids[TRAIN], validation=ids[VALIDATION], test=ids[TEST])


def _position(key: object, seed: int) -> Fraction:
    """A stable pseudo-random number in [0, 1) for a key: the first 8 bytes of SHA-256 of `"{seed}:{key}"`,
    read as a big-endian integer and divided by 2**64.

    Unlike `hash()`, it is the same on every machine and in every run. It is an exact fraction, so it is
    never rounded up to 1.
    """
    digest = hashlib.sha256(f"{seed}:{key}".encode()).digest()
    return Fraction(int.from_bytes(digest[:8], "big"), 2**64)


def _repository_part(position: Fraction, validation_share: float, test_share: float) -> str:
    """The part of a repository at a given position in [0, 1).

    The shares are read as the decimals they are written as (0.15 is exactly 15/100), so the boundaries
    are exactly 0.20 and 0.35, with no floating-point rounding.
    """
    test_limit = Fraction(str(test_share))
    if position < test_limit:
        return TEST
    if position < test_limit + Fraction(str(validation_share)):
        return VALIDATION
    return TRAIN


def _midnight(day: date) -> pd.Timestamp:
    """The start of a day, as a naive UTC timestamp like `created_at`."""
    return pd.Timestamp(day)


def _share_before(created: pd.Series, day: date) -> float:
    """The share of PRs created before a day starts."""
    return float((created < _midnight(day)).mean())


def _summarize_split(frame: pd.DataFrame, split: Split) -> dict[str, Any]:
    """The label-free numbers of one split, part by part."""
    with_part = frame.merge(split.frame(), on="pr_id", how="left", validate="one_to_one")
    summary = {}
    for part in PARTS:
        rows = with_part[with_part["part"] == part]
        summary[part] = {
            "prs": len(rows),
            "share_of_prs": round(len(rows) / len(frame), 4) if len(frame) else 0.0,
            "repositories": int(rows["repo_id"].nunique()),
            "first_created_at": rows["created_at"].min().isoformat() if len(rows) else None,
            "last_created_at": rows["created_at"].max().isoformat() if len(rows) else None,
            "prs_per_agent": {
                str(agent): int(n) for agent, n in rows["agent"].value_counts().sort_index().items()
            },
        }
    return summary


if __name__ == "__main__":
    main()

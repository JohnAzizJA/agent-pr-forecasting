"""The shared splits: no time or repository leakage, each agent held out, deterministic and label-free.

The synthetic table has 60 PRs, one a day at 00:00 from 2026-01-01, in 20 repositories and from three
agents. With the dates below, PRs 0-41 are before VALIDATION_START, PR 42 is created exactly at it, and
PRs 52-59 are on or after TEST_START (PR 52 exactly at it).
"""

import hashlib
from collections.abc import Callable
from datetime import date, datetime, timedelta
from fractions import Fraction

import pandas as pd
import pytest

from core import config, splits

START = datetime(2026, 1, 1)
VALIDATION_START = date(2026, 2, 12)
TEST_START = date(2026, 2, 22)
N_PRS = 60
N_REPOS = 20
AGENTS = ("Codex", "Copilot", "Devin")


def make_prs(n: int = N_PRS) -> pd.DataFrame:
    """`n` synthetic PRs: PR i is created i days after START, in repository i % 20, by agent i % 3."""
    return pd.DataFrame(
        {
            "pr_id": [1000 + i for i in range(n)],
            "repo_id": [i % N_REPOS for i in range(n)],
            "agent": [AGENTS[i % len(AGENTS)] for i in range(n)],
            "created_at": [START + timedelta(days=i) for i in range(n)],
        }
    )


def time_split(prs: pd.DataFrame) -> splits.Split:
    """The time split at the test dates."""
    return splits.time_split(prs, validation_start=VALIDATION_START, test_start=TEST_START)


def created(prs: pd.DataFrame, ids: frozenset[int]) -> pd.Series:
    """The creation times of the given PRs."""
    return prs.loc[prs["pr_id"].isin(ids), "created_at"]


def assert_partition(split: splits.Split, prs: pd.DataFrame) -> None:
    """The three parts do not overlap and together hold every PR."""
    assert not split.train & split.validation
    assert not split.train & split.test
    assert not split.validation & split.test
    assert split.train | split.validation | split.test == set(prs["pr_id"])


def test_time_split_orders_parts_and_covers_every_pr() -> None:
    prs = make_prs()
    split = time_split(prs)
    assert_partition(split, prs)
    assert created(prs, split.train).max() < created(prs, split.validation).min()
    assert created(prs, split.validation).max() < created(prs, split.test).min()
    assert (len(split.train), len(split.validation), len(split.test)) == (42, 10, 8)


def test_time_split_puts_a_pr_at_a_boundary_in_the_later_part() -> None:
    split = time_split(make_prs())
    assert 1042 in split.validation
    assert 1052 in split.test


def test_time_split_is_unchanged_by_later_prs() -> None:
    earlier_prs = make_prs(50)
    earlier = time_split(earlier_prs)
    with_later = time_split(make_prs(N_PRS))
    earlier_ids = set(earlier_prs["pr_id"])
    for part in splits.PARTS:
        assert earlier.part(part) == with_later.part(part) & earlier_ids


def test_repository_split_never_puts_a_repository_in_two_parts() -> None:
    prs = make_prs()
    split = splits.repository_split(prs)
    assert_partition(split, prs)
    repos = {part: set(prs.loc[prs["pr_id"].isin(split.part(part)), "repo_id"]) for part in splits.PARTS}
    assert not repos["train"] & repos["validation"]
    assert not repos["train"] & repos["test"]
    assert not repos["validation"] & repos["test"]
    assert all(repos[part] for part in splits.PARTS), "the fixture needs repositories in every part"
    for part, repo_ids in repos.items():
        assert all(expected_repository_part(repo) == part for repo in repo_ids)


def expected_repository_part(repo: int, seed: int = config.SEED) -> str:
    """The documented rule, written out independently in whole numbers: SHA-256 of "{seed}:{repo_id}",
    first 8 bytes / 2**64, below 0.20 test, below 0.35 validation (the shares in core.config)."""
    assert (config.REPOSITORY_SPLIT_TEST_SHARE, config.REPOSITORY_SPLIT_VALIDATION_SHARE) == (0.20, 0.15)
    position = int.from_bytes(hashlib.sha256(f"{seed}:{repo}".encode()).digest()[:8], "big")
    if position * 100 < 20 * 2**64:
        return "test"
    if position * 100 < 35 * 2**64:
        return "validation"
    return "train"


@pytest.mark.parametrize(
    ("position", "part"),
    [
        (Fraction(0), "test"),
        (Fraction(1, 5) - Fraction(1, 2**64), "test"),
        (Fraction(1, 5), "validation"),
        (Fraction(7, 20) - Fraction(1, 2**64), "validation"),
        (Fraction(7, 20), "train"),
        (Fraction(2**64 - 1, 2**64), "train"),
    ],
)
def test_repository_part_boundaries_are_exactly_020_and_035(position: Fraction, part: str) -> None:
    assert splits._repository_part(position, validation_share=0.15, test_share=0.20) == part


def test_repository_split_shares_are_close_to_the_configured_ones() -> None:
    prs = pd.DataFrame(
        {"pr_id": range(20_000), "repo_id": range(20_000), "agent": "Codex", "created_at": START}
    )
    split = splits.repository_split(prs)
    assert len(split.test) / 20_000 == pytest.approx(config.REPOSITORY_SPLIT_TEST_SHARE, abs=0.01)
    assert len(split.validation) / 20_000 == pytest.approx(config.REPOSITORY_SPLIT_VALIDATION_SHARE, abs=0.01)


@pytest.mark.parametrize(
    "subset",
    [
        lambda prs: prs[prs["agent"] == "Copilot"],
        lambda prs: prs.iloc[::2],
        lambda prs: prs.head(7),
        lambda prs: prs.sample(frac=0.3, random_state=3),
    ],
    ids=["one agent", "every other PR", "first PRs", "random sample"],
)
def test_repository_split_gives_each_repository_the_same_part_on_any_subset(
    subset: Callable[[pd.DataFrame], pd.DataFrame],
) -> None:
    prs = make_prs()
    full = splits.repository_split(prs)
    some = subset(prs)
    on_subset = splits.repository_split(some)
    ids = set(some["pr_id"])
    for part in splits.PARTS:
        assert on_subset.part(part) == full.part(part) & ids


def test_repository_split_ignores_row_order_and_depends_on_the_seed() -> None:
    prs = make_prs()
    shuffled = prs.sample(frac=1, random_state=7).reset_index(drop=True)
    assert splits.repository_split(prs) == splits.repository_split(shuffled)
    assert splits.repository_split(prs, seed=1) != splits.repository_split(prs, seed=2)


def test_agent_splits_hold_out_each_agent_only_in_test() -> None:
    prs = make_prs()
    agent_splits = list(splits.agent_splits(prs, validation_start=TEST_START))
    assert [split.name for split in agent_splits] == [f"agent:{agent}" for agent in AGENTS]
    for agent, split in zip(AGENTS, agent_splits, strict=True):
        assert_partition(split, prs)
        held_out = set(prs.loc[prs["agent"] == agent, "pr_id"])
        assert split.test == held_out
        assert not (split.train | split.validation) & held_out
        assert created(prs, split.train).max() < pd.Timestamp(TEST_START)
        assert created(prs, split.validation).min() >= pd.Timestamp(TEST_START)


def test_every_split_is_the_same_when_run_twice() -> None:
    prs = make_prs()
    assert time_split(prs) == time_split(prs)
    assert splits.repository_split(prs) == splits.repository_split(prs)
    assert list(splits.agent_splits(prs)) == list(splits.agent_splits(prs))


def test_splits_ignore_labels_and_flags() -> None:
    prs = make_prs()
    with_outcomes = prs.assign(merged=[i % 2 == 0 for i in range(N_PRS)], force_pushed=True, label=1)
    assert time_split(prs) == time_split(with_outcomes)
    assert splits.repository_split(prs) == splits.repository_split(with_outcomes)
    assert list(splits.agent_splits(prs)) == list(splits.agent_splits(with_outcomes))


def test_time_zone_aware_times_are_read_as_utc() -> None:
    prs = make_prs()
    aware = prs.assign(created_at=prs["created_at"].dt.tz_localize("UTC").dt.tz_convert("Africa/Cairo"))
    assert time_split(prs) == time_split(aware)


@pytest.mark.parametrize(
    "broken",
    [
        make_prs().drop(columns="agent"),
        pd.concat([make_prs(), make_prs().head(1)]),
        make_prs().assign(repo_id=None),
    ],
    ids=["missing column", "duplicate pr_id", "missing values"],
)
def test_bad_input_is_rejected(broken: pd.DataFrame) -> None:
    with pytest.raises(ValueError):
        splits.repository_split(broken)


def test_summary_counts_add_up() -> None:
    prs = make_prs()
    summary = splits.summarize(prs, [time_split(prs), splits.repository_split(prs)])
    for parts in summary.values():
        assert sum(numbers["prs"] for numbers in parts.values()) == N_PRS
        for agent in AGENTS:
            total = sum(numbers["prs_per_agent"].get(agent, 0) for numbers in parts.values())
            assert total == N_PRS // len(AGENTS)
    assert summary["time"]["validation"]["first_created_at"] == "2026-02-12T00:00:00"


def test_time_cutoffs_pick_the_closest_day_boundary() -> None:
    prs = make_prs(100)
    assert splits.time_cutoffs(prs, quantiles=(0.70, 0.85)) == [
        (START + timedelta(days=70)).date(),
        (START + timedelta(days=85)).date(),
    ]


def test_configured_split_settings_are_consistent() -> None:
    assert config.TIME_SPLIT_VALIDATION_START < config.TIME_SPLIT_TEST_START <= config.AIDEV_CUTOFF
    assert config.REPOSITORY_SPLIT_VALIDATION_SHARE + config.REPOSITORY_SPLIT_TEST_SHARE < 1

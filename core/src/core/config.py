"""Project settings: the one place that reads .env and the environment.

Every path, the AIDev pin, the data cutoff and the random seed come from here, so everyone sees the same
data the same way. Variables are listed in `.env.example`; a variable set in the environment overrides
the same one in `.env`.
"""

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = REPO_ROOT / ".env"

SEED = 42

AIDEV_V5_REVISION = "b8dc67df93e7c11f6f20c84129db7232eb1ec253"
AIDEV_CUTOFF = date(2026, 3, 31)
"""Last day of AIDev v5 data, inclusive: records created after this day are dropped."""

TIME_SPLIT_VALIDATION_START = date(2026, 2, 26)
"""First day (00:00 UTC) of the time split's validation part; earlier PRs are train.

Fixed once from the base table (PRF-3): the day boundary closest to the 70% point of `created_at`.
70.28% of the 361,296 base-table PRs were created before it.
"""
TIME_SPLIT_TEST_START = date(2026, 3, 15)
"""First day (00:00 UTC) of the time split's test part; also where the held-out-agent split's validation
starts. Fixed once from the base table (PRF-3): the day boundary closest to the 85% point of
`created_at`. 84.67% of the 361,296 base-table PRs were created before it.
"""
REPOSITORY_SPLIT_VALIDATION_SHARE = 0.15
"""Share of repositories held out for validation in the held-out-repository split."""
REPOSITORY_SPLIT_TEST_SHARE = 0.20
"""Share of repositories held out for test in the held-out-repository split."""

EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
"""The one sentence model `core.embeddings` uses: small, runs on a laptop CPU."""
EMBEDDING_MODEL_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
"""The Hugging Face commit of `EMBEDDING_MODEL`, pinned so every teammate gets the same vectors."""
EMBEDDING_DIMENSIONS = 384
"""Length of each vector `EMBEDDING_MODEL` returns."""
EMBEDDING_BATCH_SIZE = 64
"""Texts encoded per batch on CPU."""
EMBEDDING_SIMILARITY_THRESHOLD = 0.4
"""Cosine similarity at or above which (`>=`) two short texts mean the same (feasibility tests)."""

REQUIRED_VARIABLES = ("AIDEV_BASE", "AIDEV_REVISION", "DATA_DIR")

DEFAULT_MLFLOW_TRACKING_URI = "./mlruns"
"""Local MLflow folder (gitignored), used when MLFLOW_TRACKING_URI is not set."""
MLFLOW_DATABASE = "mlflow.db"
"""The SQLite file inside a local MLflow folder; MLflow no longer accepts plain folder stores."""


class ConfigError(RuntimeError):
    """A setting is missing or wrong."""


@dataclass(frozen=True)
class Settings:
    """Settings read from .env and the environment."""

    aidev_base: Path
    aidev_revision: str
    data_dir: Path


@dataclass(frozen=True)
class ModelPaths:
    """Where a model writes its outputs."""

    outputs: Path
    labels: Path
    features: Path
    model: Path
    metrics: Path
    report: Path


@dataclass(frozen=True)
class InterimPaths:
    """Shared tables built from AIDev, under `DATA_DIR/interim/`."""

    base_table: Path
    base_table_steps: Path
    commits: Path
    commits_steps: Path
    commits_check: Path
    review_heads: Path
    review_heads_steps: Path
    commit_details: Path
    commit_details_steps: Path
    duckdb_temp: Path
    splits_summary: Path
    hunks: Path
    comment_hunks: Path
    hunks_steps: Path
    hunks_check_sheet: Path
    sessions: Path
    embeddings: Path
    moments: Path
    moments_steps: Path
    pr_features: Path
    pr_features_steps: Path
    claude_model: Path
    claude_model_steps: Path
    instruction_changes: Path
    instruction_changes_steps: Path


@dataclass(frozen=True)
class GithubFilesPaths:
    """Instruction, workflow and build files mined from GitHub, under `DATA_DIR/mined/github_files/`."""

    folder: Path
    repositories: Path
    index: Path
    steps: Path


@dataclass(frozen=True)
class MlflowStore:
    """Where MLflow keeps runs. `folder` and `artifact_root` are set only for a local store."""

    tracking_uri: str
    folder: Path | None
    artifact_root: str | None


def load_settings(env_file: Path = ENV_FILE) -> Settings:
    """Read and check the required variables from the environment and `env_file`."""
    values = {}
    for name in REQUIRED_VARIABLES:
        value = _lookup(name, env_file)
        if not value:
            raise ConfigError(
                f"{name} is not set. Add it to {env_file.name} (.env.example lists every variable)."
            )
        values[name] = value.strip()

    if values["AIDEV_REVISION"] != AIDEV_V5_REVISION:
        raise ConfigError(
            f"AIDEV_REVISION is {values['AIDEV_REVISION']}, but the project is pinned to AIDev v5 "
            f"({AIDEV_V5_REVISION}). Use the value from .env.example."
        )

    aidev_base = _resolve(values["AIDEV_BASE"])
    if not aidev_base.is_dir():
        raise ConfigError(
            f"AIDEV_BASE is {aidev_base}, which is not a folder. Point it to the local AIDev v5 parquet "
            "files (see dataset/README.md)."
        )
    return Settings(
        aidev_base=aidev_base,
        aidev_revision=values["AIDEV_REVISION"],
        data_dir=_resolve(values["DATA_DIR"]),
    )


def model_paths(model: str) -> ModelPaths:
    """The standard output paths of a model under `models/<model>/outputs/`."""
    outputs = REPO_ROOT / "models" / model / "outputs"
    return ModelPaths(
        outputs=outputs,
        labels=outputs / "labels.parquet",
        features=outputs / "features.parquet",
        model=outputs / "model",
        metrics=outputs / "eval" / "metrics.json",
        report=outputs / "eval" / "report.md",
    )


def interim_paths(data_dir: Path) -> InterimPaths:
    """Where the shared tables built from AIDev are saved, under `data_dir/interim/`."""
    interim = data_dir / "interim"
    return InterimPaths(
        base_table=interim / "base_prs.parquet",
        base_table_steps=interim / "base_prs_steps.json",
        commits=interim / "commits.parquet",
        commits_steps=interim / "commits_steps.json",
        commits_check=interim / "commits_check.json",
        review_heads=interim / "review_heads.parquet",
        review_heads_steps=interim / "review_heads_steps.json",
        commit_details=interim / "pr_commit_details.parquet",
        commit_details_steps=interim / "pr_commit_details_steps.json",
        duckdb_temp=interim / ".duckdb_tmp",
        splits_summary=interim / "splits_summary.json",
        hunks=interim / "hunks.parquet",
        comment_hunks=interim / "comment_hunks.parquet",
        hunks_steps=interim / "hunks_steps.json",
        hunks_check_sheet=interim / "hunks_check_sheet.md",
        sessions=interim / "sessions",
        embeddings=interim / "embeddings",
        moments=interim / "moments.parquet",
        moments_steps=interim / "moments_steps.json",
        pr_features=interim / "pr_features.parquet",
        pr_features_steps=interim / "pr_features_steps.json",
        claude_model=interim / "claude_model.parquet",
        claude_model_steps=interim / "claude_model_steps.json",
        instruction_changes=interim / "instruction_changes.parquet",
        instruction_changes_steps=interim / "instruction_changes_steps.json",
    )


def github_files_paths(data_dir: Path) -> GithubFilesPaths:
    """Where `core.github_files` keeps its repository list, the raw files, their index and its counts."""
    folder = data_dir / "mined" / "github_files"
    return GithubFilesPaths(
        folder=folder,
        repositories=folder / "repositories.parquet",
        index=folder / "index.parquet",
        steps=folder / "github_files_steps.json",
    )


@dataclass(frozen=True)
class KitPaths:
    """Data of the setup kit's checks: the description-diff study and the checks' evaluation."""

    study: Path
    checks: Path


def kit_paths(data_dir: Path) -> KitPaths:
    """Where the kit keeps the study's labelled PRs (`raw/pr_mci/`) and its checks' evaluation outputs."""
    return KitPaths(study=data_dir / "raw" / "pr_mci", checks=data_dir / "interim" / "kit_checks")


def kit_embedding_cache() -> Path:
    """Where the kit's Stop hook caches embeddings on a developer's machine: their user cache, never the
    repository it runs in (which has no `DATA_DIR`)."""
    return Path.home() / ".cache" / "prf-kit" / "embeddings"


def github_tokens(env_file: Path = ENV_FILE) -> tuple[str, ...]:
    """The GitHub tokens in `GITHUB_TOKENS` (comma-separated). Never print, log or store them."""
    value = _lookup("GITHUB_TOKENS", env_file) or ""
    tokens = tuple(token.strip() for token in value.split(",") if token.strip())
    if not tokens:
        raise ConfigError(
            f"GITHUB_TOKENS is not set. Add one or more tokens to {env_file.name} (.env.example lists it)."
        )
    return tokens


def mlflow_store(env_file: Path = ENV_FILE) -> MlflowStore:
    """Where MLflow runs are kept: a server URI as given, or a local folder holding a SQLite store."""
    value = (_lookup("MLFLOW_TRACKING_URI", env_file) or DEFAULT_MLFLOW_TRACKING_URI).strip()
    if value.startswith("file:"):
        raise ConfigError(
            "MLFLOW_TRACKING_URI is a file: URI, which MLflow no longer accepts. Give the folder as a "
            "plain path (e.g. ./mlruns) to get a local SQLite store, or a server URI."
        )
    if "://" in value:
        return MlflowStore(tracking_uri=value, folder=None, artifact_root=None)
    folder = _resolve(value)
    return MlflowStore(
        tracking_uri=f"sqlite:///{(folder / MLFLOW_DATABASE).as_posix()}",
        folder=folder,
        artifact_root=(folder / "artifacts").as_uri(),
    )


def _lookup(name: str, env_file: Path) -> str | None:
    """A variable from the environment, or else from `env_file`."""
    if os.environ.get(name):
        return os.environ[name]
    from_file = dotenv_values(env_file) if env_file.is_file() else {}
    return from_file.get(name)


def _resolve(path: str) -> Path:
    """A path from a setting; relative paths are taken from the repository root, not the working folder."""
    resolved = Path(path)
    return resolved if resolved.is_absolute() else (REPO_ROOT / resolved).resolve()

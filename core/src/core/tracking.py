"""Start MLflow runs the same way for every model, so any reported number traces back to its run.

One experiment per model, named after it. Run names follow `PRF-<number>-<short-name>`. Each run is
tagged with its story, the git commit, the data revision and the split, and logs its parameters and
metrics. The tracking store comes from `core.config` (`./mlruns` by default, gitignored).
"""

import logging
import re
import subprocess
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

import mlflow

from core import config

logger = logging.getLogger(__name__)

RUN_NAME = re.compile(r"^(PRF-\d+)-[a-z0-9]+(?:-[a-z0-9]+)*$")
"""`PRF-<number>-<short-name>`: the short name is lowercase words joined by hyphens."""

TAG_STORY = "story"
TAG_GIT_COMMIT = "git_commit"
TAG_GIT_DIRTY = "git_dirty"
TAG_DATA_REVISION = "data_revision"
TAG_SPLIT = "split"


class TrackingError(RuntimeError):
    """A run cannot be started the standard way."""


@contextmanager
def start_run(
    model: str,
    run_name: str,
    *,
    split: str,
    params: Mapping[str, object] | None = None,
    data_revision: str = config.AIDEV_V5_REVISION,
    store: config.MlflowStore | None = None,
) -> Iterator[mlflow.ActiveRun]:
    """Start a tagged run in the model's experiment, log its parameters, and end it on exit."""
    story = story_of(run_name)
    check_model(model)
    if not split.strip():
        raise TrackingError("split is empty. Name the split from core/splits.py the run uses.")

    experiment_id = experiment_for(model, store or config.mlflow_store())
    tags = {
        TAG_STORY: story,
        TAG_GIT_COMMIT: git_commit(),
        TAG_GIT_DIRTY: str(git_is_dirty()).lower(),
        TAG_DATA_REVISION: data_revision,
        TAG_SPLIT: split,
    }
    with mlflow.start_run(experiment_id=experiment_id, run_name=run_name, tags=tags) as run:
        if params:
            mlflow.log_params(dict(params))
        logger.info("Started run %s in experiment %s (%s)", run_name, model, run.info.run_id)
        yield run


def experiment_for(model: str, store: config.MlflowStore) -> str:
    """Point MLflow at `store` and return the id of the model's experiment, creating it if new."""
    if store.folder is not None:
        store.folder.mkdir(parents=True, exist_ok=True)
    mlflow.set_tracking_uri(store.tracking_uri)
    client = mlflow.MlflowClient()
    experiment = client.get_experiment_by_name(model)
    if experiment is not None:
        return experiment.experiment_id
    return client.create_experiment(model, artifact_location=store.artifact_root)


def log_metrics(metrics: Mapping[str, float], step: int | None = None) -> None:
    """Log metrics to the active run."""
    if mlflow.active_run() is None:
        raise TrackingError("No active run. Log metrics inside `with start_run(...)`.")
    mlflow.log_metrics(dict(metrics), step=step)


def story_of(run_name: str) -> str:
    """The story key (`PRF-<number>`) of a run name, which must be `PRF-<number>-<short-name>`."""
    match = RUN_NAME.match(run_name)
    if match is None:
        raise TrackingError(
            f"Run name {run_name!r} must be PRF-<number>-<short-name>, e.g. PRF-36-forecast-labels."
        )
    return match.group(1)


def check_model(model: str) -> None:
    """Fail unless `model` is a model folder, so each experiment is named after a real model."""
    if not (config.REPO_ROOT / "models" / model / "pyproject.toml").is_file():
        raise TrackingError(f"{model!r} is not a folder under models/. Use the model's folder name.")


def git_commit(repo: Path = config.REPO_ROOT) -> str:
    """The commit checked out in `repo`."""
    return _git(repo, "rev-parse", "HEAD")


def git_is_dirty(repo: Path = config.REPO_ROOT) -> bool:
    """Whether `repo` has uncommitted changes, so the commit alone does not reproduce the run."""
    return bool(_git(repo, "status", "--porcelain"))


def _git(repo: Path, *args: str) -> str:
    """The output of a git command in `repo`."""
    try:
        result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        raise TrackingError(f"git {' '.join(args)} failed in {repo}: {error}") from error
    return result.stdout.strip()

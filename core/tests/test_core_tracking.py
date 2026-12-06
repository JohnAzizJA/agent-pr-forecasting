"""core.tracking starts runs the same way for every model: experiment, run name, tags, params, metrics."""

import mlflow
import pytest

from core import config, tracking


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory) -> config.MlflowStore:
    """A throwaway local MLflow store, so tests never write to the real mlruns/."""
    folder = tmp_path_factory.mktemp("mlruns")
    env_file = folder / ".env"
    env_file.write_text(f"MLFLOW_TRACKING_URI={folder.as_posix()}\n")
    with pytest.MonkeyPatch.context() as environment:
        environment.delenv("MLFLOW_TRACKING_URI", raising=False)
        return config.mlflow_store(env_file)


def client(store: config.MlflowStore) -> mlflow.MlflowClient:
    """A client reading the test store."""
    return mlflow.MlflowClient(tracking_uri=store.tracking_uri)


def finished_run(store: config.MlflowStore, run_id: str) -> mlflow.entities.Run:
    """A run read back from the store."""
    return client(store).get_run(run_id)


def test_run_is_tagged_and_logged_in_the_model_experiment(store: config.MlflowStore) -> None:
    with tracking.start_run(
        "forecast", "PRF-52-baseline", split="time", params={"seed": 42}, store=store
    ) as active:
        tracking.log_metrics({"pr_auc": 0.31})

    run = finished_run(store, active.info.run_id)
    experiment = client(store).get_experiment(run.info.experiment_id)
    assert experiment.name == "forecast"
    assert experiment.artifact_location.startswith(store.artifact_root)
    assert run.info.run_name == "PRF-52-baseline"
    assert run.data.tags[tracking.TAG_STORY] == "PRF-52"
    assert run.data.tags[tracking.TAG_GIT_COMMIT] == tracking.git_commit()
    assert run.data.tags[tracking.TAG_GIT_DIRTY] in {"true", "false"}
    assert run.data.tags[tracking.TAG_DATA_REVISION] == config.AIDEV_V5_REVISION
    assert run.data.tags[tracking.TAG_SPLIT] == "time"
    assert run.data.params == {"seed": "42"}
    assert run.data.metrics == {"pr_auc": 0.31}
    assert run.info.status == "FINISHED"


def test_runs_of_one_model_share_one_experiment(store: config.MlflowStore) -> None:
    with tracking.start_run("forecast", "PRF-52-first", split="time", store=store) as first:
        pass
    with tracking.start_run("forecast", "PRF-52-second", split="time", store=store) as second:
        pass
    assert first.info.experiment_id == second.info.experiment_id


def test_data_revision_can_name_other_data(store: config.MlflowStore) -> None:
    with tracking.start_run(
        "ai_debt", "PRF-52-mined", split="time", data_revision="mined-v1", store=store
    ) as active:
        pass
    assert finished_run(store, active.info.run_id).data.tags[tracking.TAG_DATA_REVISION] == "mined-v1"


@pytest.mark.parametrize(
    "run_name", ["baseline", "PRF-52", "PRF-52-", "prf-52-baseline", "PRF-x-baseline", "PRF-52-Base"]
)
def test_bad_run_name_fails(store: config.MlflowStore, run_name: str) -> None:
    with pytest.raises(tracking.TrackingError, match="PRF-<number>-<short-name>"):
        with tracking.start_run("forecast", run_name, split="time", store=store):
            pass


def test_unknown_model_fails(store: config.MlflowStore) -> None:
    with pytest.raises(tracking.TrackingError, match="not a folder under models"):
        with tracking.start_run("reworkk", "PRF-52-typo", split="time", store=store):
            pass


def test_empty_split_fails(store: config.MlflowStore) -> None:
    with pytest.raises(tracking.TrackingError, match="split is empty"):
        with tracking.start_run("forecast", "PRF-52-no-split", split=" ", store=store):
            pass


def test_failed_run_is_marked_failed(store: config.MlflowStore) -> None:
    with pytest.raises(ValueError):
        with tracking.start_run("forecast", "PRF-52-crash", split="time", store=store) as active:
            raise ValueError("training broke")
    assert finished_run(store, active.info.run_id).info.status == "FAILED"


def test_metrics_need_an_active_run() -> None:
    with pytest.raises(tracking.TrackingError, match="No active run"):
        tracking.log_metrics({"pr_auc": 0.5})


def test_folder_without_a_model_project_fails(store: config.MlflowStore) -> None:
    with pytest.raises(tracking.TrackingError, match="not a folder under models"):
        with tracking.start_run("rework/src", "PRF-52-not-a-model", split="time", store=store):
            pass

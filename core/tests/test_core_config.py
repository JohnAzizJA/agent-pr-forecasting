"""core.config loads the required settings and fails clearly when one is missing or wrong."""

from pathlib import Path

import pytest

from core import config


@pytest.fixture(autouse=True)
def no_settings_in_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests read only the .env files they write, never the developer's environment."""
    for name in (*config.REQUIRED_VARIABLES, "MLFLOW_TRACKING_URI"):
        monkeypatch.delenv(name, raising=False)


def write_env(folder: Path, **values: str) -> Path:
    """A .env file in `folder` with the given variables."""
    env_file = folder / ".env"
    env_file.write_text("".join(f"{name}={value}\n" for name, value in values.items()))
    return env_file


def valid_values(folder: Path) -> dict[str, str]:
    """A complete set of variables that passes every check."""
    (folder / "aidev").mkdir(exist_ok=True)
    return {
        "AIDEV_BASE": str(folder / "aidev"),
        "AIDEV_REVISION": config.AIDEV_V5_REVISION,
        "DATA_DIR": str(folder / "data"),
    }


def test_loads_valid_settings(tmp_path: Path) -> None:
    settings = config.load_settings(write_env(tmp_path, **valid_values(tmp_path)))
    assert settings.aidev_base == tmp_path / "aidev"
    assert settings.aidev_revision == config.AIDEV_V5_REVISION
    assert settings.data_dir == tmp_path / "data"


@pytest.mark.parametrize("missing", config.REQUIRED_VARIABLES)
def test_missing_variable_fails_clearly(tmp_path: Path, missing: str) -> None:
    values = valid_values(tmp_path)
    del values[missing]
    with pytest.raises(config.ConfigError, match=f"{missing} is not set"):
        config.load_settings(write_env(tmp_path, **values))


def test_empty_variable_counts_as_missing(tmp_path: Path) -> None:
    values = valid_values(tmp_path) | {"DATA_DIR": ""}
    with pytest.raises(config.ConfigError, match="DATA_DIR is not set"):
        config.load_settings(write_env(tmp_path, **values))


def test_other_revision_fails(tmp_path: Path) -> None:
    values = valid_values(tmp_path) | {"AIDEV_REVISION": "main"}
    with pytest.raises(config.ConfigError, match="pinned to AIDev v5"):
        config.load_settings(write_env(tmp_path, **values))


def test_aidev_base_must_be_a_local_folder(tmp_path: Path) -> None:
    values = valid_values(tmp_path) | {"AIDEV_BASE": "hf://datasets/hao-li/AIDev"}
    with pytest.raises(config.ConfigError, match="not a folder"):
        config.load_settings(write_env(tmp_path, **values))


def test_environment_overrides_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "elsewhere"))
    settings = config.load_settings(write_env(tmp_path, **valid_values(tmp_path)))
    assert settings.data_dir == tmp_path / "elsewhere"


def test_model_paths_are_under_the_model_outputs() -> None:
    paths = config.model_paths("forecast")
    assert paths.outputs == config.REPO_ROOT / "models" / "forecast" / "outputs"
    assert paths.metrics == paths.outputs / "eval" / "metrics.json"


def test_mlflow_store_defaults_to_sqlite_in_local_mlruns(tmp_path: Path) -> None:
    store = config.mlflow_store(write_env(tmp_path))
    folder = config.REPO_ROOT / "mlruns"
    assert store.folder == folder
    assert store.tracking_uri == f"sqlite:///{(folder / 'mlflow.db').as_posix()}"
    assert store.artifact_root == (folder / "artifacts").as_uri()


def test_mlflow_store_keeps_a_server_uri(tmp_path: Path) -> None:
    store = config.mlflow_store(write_env(tmp_path, MLFLOW_TRACKING_URI="http://localhost:5000"))
    assert store == config.MlflowStore("http://localhost:5000", folder=None, artifact_root=None)


def test_mlflow_file_uri_fails_clearly(tmp_path: Path) -> None:
    env_file = write_env(tmp_path, MLFLOW_TRACKING_URI=(tmp_path / "mlruns").as_uri())
    with pytest.raises(config.ConfigError, match="plain path"):
        config.mlflow_store(env_file)

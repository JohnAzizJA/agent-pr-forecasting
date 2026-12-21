from pathlib import Path

from backend.main import CONFIG_ERROR_DETAIL, STATUS_CONFIG_ERROR, STATUS_OK, create_app
from core.config import ConfigError, Settings
from fastapi.testclient import TestClient

FAKE_SETTINGS = Settings(aidev_base=Path("aidev"), aidev_revision="abc123", data_dir=Path("data"))


def test_health_reports_ok_and_data_revision() -> None:
    client = TestClient(create_app(lambda: FAKE_SETTINGS))

    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": STATUS_OK, "data_revision": "abc123"}


def test_health_reports_missing_settings_without_leaking_them() -> None:
    def missing_settings() -> Settings:
        raise ConfigError("AIDEV_BASE is C:/private/path, which is not a folder.")

    response = TestClient(create_app(missing_settings)).get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": STATUS_CONFIG_ERROR, "detail": CONFIG_ERROR_DETAIL}

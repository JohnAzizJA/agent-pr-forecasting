"""The FastAPI app. Start it with `uv run uvicorn backend.main:app --reload --port 8000` (see README)."""

import logging
from collections.abc import Callable

from core.config import ConfigError, Settings, load_settings
from fastapi import APIRouter, FastAPI

logger = logging.getLogger(__name__)

API_PREFIX = "/api"
"""Every endpoint lives under this path, the same one the frontend calls."""

STATUS_OK = "ok"
STATUS_CONFIG_ERROR = "config_error"
CONFIG_ERROR_DETAIL = "The backend's settings are missing or wrong; its log says which."


def create_app(settings_loader: Callable[[], Settings] = load_settings) -> FastAPI:
    """Build the app; `settings_loader` reads the settings (tests pass a fake one)."""
    app = FastAPI(title="Agent PR Forecasting")
    api = APIRouter(prefix=API_PREFIX)

    @api.get("/health")
    def health() -> dict[str, str]:
        """Say whether the backend is up and its settings load; report the AIDev revision it uses."""
        try:
            settings = settings_loader()
        except ConfigError as error:
            logger.warning("Settings did not load: %s", error)
            return {"status": STATUS_CONFIG_ERROR, "detail": CONFIG_ERROR_DETAIL}
        return {"status": STATUS_OK, "data_revision": settings.aidev_revision}

    app.include_router(api)
    return app


app = create_app()

"""Use the workspace connection while keeping the RSI experiment's own budgets."""

from dataclasses import replace

from tracelens.config import Settings
from tracelens.diagnosis.engines.trajdebug.transport import configure_model
from tracelens.model_runtime.connections import ModelConnections, environment_runtime


def evaluation_settings():
    settings = Settings()
    connection = ModelConnections(settings.data_dir).default()
    if connection:
        return replace(settings, **{key: connection[key] for key in ("model", "base_url", "api_key", "headers", "stream")})
    return replace(settings, stream=environment_runtime(settings.data_dir).get("stream", settings.stream))


def configure_evaluation_model(model, settings):
    if model is not None:
        configure_model(model, stream=settings.stream, headers=settings.headers)

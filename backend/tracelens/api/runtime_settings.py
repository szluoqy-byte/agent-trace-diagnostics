"""Manage diagnosis runtime settings for the active or environment model."""

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import Field

from tracelens.model_runtime.execution import active_execution, runtime_snapshot
from tracelens.contracts import Contract

RUNTIME_SETTINGS_PATH = '/api/runtime-settings'


class RuntimeSettingsInput(Contract):
    concurrency: int | None = Field(default=None, ge=1, le=8)
    max_retries: int | None = Field(default=None, ge=0, le=5)
    timeout: float | None = Field(default=None, ge=5, le=600)
    llm_concurrency: int | None = Field(default=None, ge=1, le=16)
    max_tokens: int | None = Field(default=None, ge=1024, le=131072)
    cluster_json_mode: bool | None = None


class RuntimeSettingsUpdate(RuntimeSettingsInput):
    stream: bool | None = Field(default=None, strict=True)


def attach_runtime_settings_routes(app, store, settings, queue):
    router = APIRouter(prefix=RUNTIME_SETTINGS_PATH)

    @router.get('')
    def get_runtime_settings(scope: Literal['active', 'environment'] = 'active'):
        if scope == 'environment':
            return {**runtime_snapshot(settings), 'stream': settings.stream}
        return runtime_snapshot(active_execution(store, settings)[0])

    @router.put('')
    async def update_runtime_settings(body: RuntimeSettingsUpdate, scope: Literal['active', 'environment'] = 'active'):
        if body.stream is not None and scope != 'environment':
            raise HTTPException(422, '请在对应的模型连接中设置响应方式')
        changes = body.model_dump(exclude_none=True)
        updated = store.model_connections.update_default_runtime(changes) if scope == 'active' else None
        if updated is not None:
            values = {**runtime_snapshot(settings), **updated}
        else:
            values = {**runtime_snapshot(settings), **changes}
            if scope == 'environment':
                values.setdefault('stream', settings.stream)
            store.save_runtime_settings({'stream': settings.stream, **values})
            for key, value in values.items():
                setattr(settings, key, value)
        await queue.apply_settings()
        return values

    app.include_router(router)

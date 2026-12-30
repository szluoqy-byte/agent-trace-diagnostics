"""Batch inspection endpoints for the trace library and shared task list."""

import json
from typing import Literal

from fastapi import HTTPException
from fastapi.responses import Response
from pydantic import Field, model_validator

from tracelens.api.records import require_trace
from tracelens.storage.cancellation import with_parent
from tracelens.contracts import Contract
from tracelens.diagnosis import inspection
from tracelens.model_runtime.execution import run_settings, selected_execution, snapshot
from tracelens.observability import log_event
from tracelens.storage.business_results import with_analysis_business
from tracelens.trajectories.models import OutcomeDeviation
from tracelens.trajectories.snapshots import trace_for_report
from tracelens.trajectories.sources import trace_with_source_summary


class InspectionScope(Contract):
    trace_ids: list[str] = Field(min_length=1, max_length=500)


class InspectionModel(Contract):
    model_connection_id: str | None = Field(default=None, min_length=1, max_length=100)


class InspectionStart(InspectionModel):
    skip_only: bool = False


class InspectionCreate(InspectionScope, InspectionModel):
    revision: str = Field(min_length=64, max_length=64)
    name: str = Field(min_length=1, max_length=100)
    prompt_language: Literal['zh', 'en'] = 'zh'
    start: bool = True


class InspectionReview(Contract):
    trace_id: str = Field(min_length=1, max_length=100)
    decision: Literal['confirmed', 'rejected', 'reset', 'deferred']
    notes: str = Field(default='', max_length=5000)


class InspectionAdoption(Contract):
    trace_id: str = Field(min_length=1, max_length=100)
    outcome: Literal['succeeded', 'failed'] | None = None
    analysis: OutcomeDeviation | None = None

    @model_validator(mode='after')
    def require_edited_pair(self):
        if (self.outcome is None) != (self.analysis is None) or self.analysis == '':
            raise ValueError('编辑采纳时需同时提交业务结果和对应分析。')
        return self


def register_inspections(router, store, settings, checked):
    def saved_config(task_id):
        config = store.inspection_config(task_id)
        if config is None:
            raise HTTPException(404, '结果质检任务不存在。')
        return config

    def configuration(connection_id, language, *, start=True):
        execution, selected = checked(lambda: selected_execution(store, settings, connection_id))
        if start and not execution.ready:
            raise HTTPException(409, '请选择可用的质检模型，或先保存草稿。')
        config = snapshot(execution, selected, language)
        config.pop('upstream_commit')
        config['engine'] = inspection.ENGINE_VERSION
        return config

    @router.post('/inspection-tasks/preview')
    def preview(body: InspectionScope):
        return checked(lambda: store.inspection_preview(body.trace_ids, allow_demo=settings.enable_validation_data))

    @router.post('/inspection-tasks')
    def create(body: InspectionCreate):
        if not body.name.strip():
            raise HTTPException(422, '请输入任务名称。')

        def load_config():
            return configuration(body.model_connection_id, body.prompt_language, start=body.start)

        task_id = checked(lambda: store.create_inspection(
            body.name.strip(), body.trace_ids, body.revision, load_config,
            start=body.start, allow_demo=settings.enable_validation_data))
        status = 'queued' if body.start else 'draft'
        log_event('inspection.created', task_id=task_id, outcome=status, trace_count=len(set(body.trace_ids)))
        return {'id': task_id, 'status': status}

    @router.get('/inspection-tasks/{task_id}')
    def detail(task_id: str):
        report = store.inspection_detail(task_id)
        if not report:
            raise HTTPException(404, '结果质检任务不存在。')
        return with_parent(store, report)

    @router.post('/inspection-tasks/{task_id}/start')
    def start(task_id: str, body: InspectionStart | None = None):
        saved = saved_config(task_id)
        model_id = (body and body.model_connection_id) or saved.get('model_connection_id')
        def load_config():
            # A user closing a fully assessed draft did not authorize any model calls.
            if body and body.skip_only:
                raise ValueError('业务分析已变更，请刷新任务后重新核对质检范围。')
            return configuration(model_id, saved['prompt_language'])

        status = checked(lambda: store.enqueue_inspection(task_id, load_config))
        log_event('inspection.scheduled', task_id=task_id, outcome=status)
        return {'id': task_id, 'status': status}

    @router.post('/inspection-tasks/{task_id}/retry')
    def retry(task_id: str):
        config = saved_config(task_id)

        def load_config():
            if not run_settings(store, settings, config).ready:
                raise HTTPException(409, '原质检模型不可用，请检查系统设置。')
            return config

        status = checked(lambda: store.enqueue_inspection(task_id, load_config, retry=True))
        log_event('inspection.retry', task_id=task_id, outcome=status)
        return {'id': task_id, 'status': status}

    @router.post('/inspection-tasks/{task_id}/reviews')
    def review(task_id: str, body: InspectionReview):
        return checked(lambda: store.review_inspection(task_id, body.trace_id, body.decision, body.notes.strip()))

    @router.post('/inspection-tasks/{task_id}/adopt')
    def adopt(task_id: str, body: InspectionAdoption):
        return checked(lambda: store.adopt_inspection(task_id, body.trace_id, outcome=body.outcome,
                                                      analysis=body.analysis))

    @router.get('/inspection-tasks/{task_id}/traces/{trace_id}')
    def trace(task_id: str, trace_id: str):
        source = store.inspection_source(task_id, trace_id)
        if not source:
            raise HTTPException(404, '该轨迹不属于本次结果质检任务。')
        record = with_analysis_business(require_trace(store, trace_id), source)
        return {'trace': trace_with_source_summary(trace_for_report(record, source))}

    @router.get('/inspection-tasks/{task_id}/export')
    def export(task_id: str):
        report = store.inspection_detail(task_id, for_export=True)
        if not report:
            raise HTTPException(404, '结果质检任务不存在。')
        return Response(json.dumps({'schema_version': 1, **report}, ensure_ascii=False, indent=2),
                        media_type='application/json',
                        headers={'Content-Disposition': f'attachment; filename="inspection-{task_id}.json"',
                                 'Cache-Control': 'no-store'})

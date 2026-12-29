from typing import Literal

from fastapi import HTTPException, Query
from pydantic import Field

from tracelens.contracts import Contract
from tracelens.diagnosis.modes import DEFAULT_MODE, DiagnosisMode
from tracelens.model_runtime.execution import selected_execution, snapshot
from tracelens.trajectories.models import AgentVersion

Pause = Literal['inspection', 'diagnosis', 'discovery']


class Release(Contract):
    agent: str = Field(min_length=1, max_length=128)
    agent_version: AgentVersion


class FullCreate(Release):
    revision: str = Field(min_length=1, max_length=100)
    name: str = Field(default='', max_length=100)
    pauses: list[Pause] = Field(default_factory=list, max_length=3)
    diagnosis_mode: DiagnosisMode = DEFAULT_MODE
    model_connection_id: str | None = Field(default=None, min_length=1, max_length=100)
    prompt_language: Literal['en', 'zh'] = 'en'


class Resume(Contract):
    stage: Pause
    adopt: bool = False
    issue_keys: list[str] | None = None


def register_full_analysis(router, store, settings, checked):
    def action(call):
        try:
            return checked(call)
        except LookupError as exc:
            raise HTTPException(404, '完整分析不存在。') from exc

    @router.post('/full-analyses/preview')
    def preview(body: Release):
        return checked(lambda: store.preview_full(body.agent, body.agent_version))

    @router.post('/full-analyses')
    def create(body: FullCreate):
        execution, selected = checked(lambda: selected_execution(store, settings, body.model_connection_id))
        if not execution.ready:
            raise HTTPException(409, '请先选择可用的模型连接。')
        config = snapshot(execution, selected, body.prompt_language, body.diagnosis_mode)
        task_id = checked(lambda: store.create_full(body.agent, body.agent_version, body.revision,
                                                    body.name, body.pauses, config))
        return {'id': task_id}

    @router.get('/full-analyses/{task_id}')
    def detail(task_id: str):
        return action(lambda: store.full_detail(task_id))

    @router.get('/full-analyses/{task_id}/stages/{stage}')
    def stage_rows(task_id: str, stage: Literal['inspection', 'diagnosis'],
                   page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=50)):
        return action(lambda: store.full_stage_rows(task_id, stage, page, page_size))

    @router.post('/full-analyses/{task_id}/continue')
    def resume(task_id: str, body: Resume):
        action(lambda: store.resume_full(task_id, body.stage, body.adopt, body.issue_keys))
        return detail(task_id)

    @router.post('/full-analyses/{task_id}/retry')
    def retry(task_id: str):
        action(lambda: store.retry_full(task_id))
        return detail(task_id)

    @router.post('/full-analyses/{task_id}/undo/{trace_id}')
    def undo(task_id: str, trace_id: str):
        action(lambda: store.undo_full(task_id, trace_id))
        return detail(task_id)

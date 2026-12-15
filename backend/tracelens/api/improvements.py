"""Create a recommendation task from library results or a specific diagnosis run."""

from typing import Literal

from fastapi import HTTPException
from pydantic import Field, model_validator

from tracelens.contracts import Contract
from tracelens.api.diagnoses import job_detail
from tracelens.api.records import require_job, require_trace
from tracelens.diagnosis.gdeclaw_input import trace_for_report
from tracelens.diagnosis.review_policy import job_review_status
from tracelens.storage.business_results import with_analysis_business
from tracelens.trajectories.sources import trace_with_source_summary
from tracelens.model_runtime.execution import selected_execution, snapshot, run_settings
from tracelens.observability import log_event
from tracelens.storage.improvement_inputs import preview


class ImprovementScope(Contract):
    trace_ids: list[str] | None = Field(default=None, min_length=1, max_length=500)
    source_task_id: str | None = Field(default=None, min_length=1, max_length=100)
    source_run_id: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode='after')
    def check_source(self):
        if bool(self.source_run_id) != bool(self.source_task_id) or not (self.source_run_id or self.trace_ids):
            raise ValueError('请选择轨迹或指定来源诊断任务及分析记录。')
        return self


class ImprovementStart(Contract):
    model_connection_id: str = Field(min_length=1, max_length=100)
    restart: bool = False


class ImprovementCreate(ImprovementScope):
    revision: str = Field(min_length=64, max_length=64)
    name: str = Field(min_length=1, max_length=100)
    goal: str = Field(default='', max_length=1000)
    prompt_language: Literal['zh', 'en'] = 'zh'
    model_connection_id: str | None = Field(default=None, min_length=1, max_length=100)
    start: bool = True


def register_improvements(router, store, settings, checked):
    def resolve(body, goal=''):
        return checked(lambda: store.improvement_scope(
            body.source_task_id, body.source_run_id, body.trace_ids, goal))

    @router.post('/improvement-tasks/preview')
    def inspect_inputs(body: ImprovementScope):
        return preview(resolve(body))

    def configuration(model_id, language, start=True):
        if start and not model_id:
            raise HTTPException(422, '请选择分析模型。')
        execution, connection_id = checked(lambda: selected_execution(store, settings, model_id))
        if start and not execution.ready:
            raise HTTPException(409, '所选分析模型不可用，请检查系统设置。')
        config = snapshot(execution, connection_id, language)
        config.pop('engine')
        config.pop('upstream_commit')
        return config

    @router.post('/improvement-tasks')
    def create(body: ImprovementCreate):
        if not body.name.strip():
            raise HTTPException(422, '请输入任务名称。')
        config = configuration(body.model_connection_id, body.prompt_language, body.start)
        scope = resolve(body, body.goal.strip())
        task_id = checked(lambda: store.create_improvement(body.name.strip(), config, scope, body.revision, start=body.start))
        if not body.start:
            log_event('improvement.draft_saved', task_id=task_id, trace_count=scope['included'])
            return {'id': task_id, 'status': 'draft'}
        log_event('improvement.scheduled', task_id=task_id, report_id=task_id,
                  trace_count=scope['included'], outcome='queued')
        return {'id': task_id, 'status': 'queued'}

    @router.get('/improvement-tasks/{task_id}')
    def report(task_id: str):
        result = store.improvement_detail(task_id)
        if not result:
            raise HTTPException(404, '改进建议任务不存在。')
        return result

    @router.post('/improvement-tasks/{task_id}/start')
    def start(task_id: str, body: ImprovementStart):
        original = store.improvement_config(task_id)
        if original is None:
            raise HTTPException(404, '改进建议任务不存在。')
        config = configuration(body.model_connection_id, original.get('prompt_language', 'en'))
        checked(lambda: store.start_improvement(task_id, config, restart=body.restart))
        log_event('improvement.scheduled', task_id=task_id, report_id=task_id, outcome='queued')
        return {'id': task_id, 'status': 'queued'}

    @router.post('/improvement-tasks/{task_id}/retry')
    def retry(task_id: str):
        config = store.improvement_config(task_id)
        if config is None:
            raise HTTPException(404, '改进建议任务不存在。')
        if not run_settings(store, settings, config).ready:
            raise HTTPException(409, '原分析模型不可用，请检查系统设置。')
        checked(lambda: store.retry_improvement(task_id))
        log_event('improvement.scheduled', task_id=task_id, report_id=task_id, outcome='queued')
        return {'id': task_id, 'status': 'queued'}

    @router.get('/improvement-tasks/{task_id}/traces/{trace_id}')
    def evidence(task_id: str, trace_id: str):
        # Use the exact job and review, including after a reset or a newer diagnosis.
        result = report(task_id)
        scope = result['snapshot']
        records = scope.get('records') or [s for group in scope['agents'] for s in group['samples']]
        record = next((r for r in records if r['trace_id'] == trace_id and not r.get('reason')), None)
        if not record or record.get('job_id') not in result['available_jobs']:
            raise HTTPException(404, '原诊断记录不可用，请查看报告保留的证据。')
        job_id = record['job_id']
        job = job_detail(store, job_id)
        if job['trace_id'] != trace_id:
            raise HTTPException(404, '证据与原诊断不匹配。')
        reviews = [r for r in store.reviews(job_id, include_history=True) if r['id'] == record.get('review_id')]
        job.update(read_only=True, reviews=reviews, review_status=job_review_status(job, reviews))
        trace = with_analysis_business(require_trace(store, trace_id), job)
        trace = trace_for_report(trace, require_job(store, job_id).get('result'))
        return {'trace': trace_with_source_summary(trace), 'job': job, 'name': result['name'], 'step': record['step']}

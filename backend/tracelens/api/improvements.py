"""Discover problems from diagnoses and recommend changes for saved groups."""

from typing import Literal

from fastapi import HTTPException
from pydantic import Field, model_validator

from tracelens.contracts import Contract
from tracelens.api.diagnoses import job_detail
from tracelens.api.records import require_job, require_trace
from tracelens.trajectories.snapshots import trace_for_report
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

    discovery_id: str | None = Field(default=None, min_length=1, max_length=100)
    issue_keys: list[str] | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode='after')
    def check_source(self):
        if self.discovery_id:
            if self.trace_ids or self.source_task_id or self.source_run_id:
                raise ValueError('已选择问题时不能另行指定轨迹。')
            return self
        if self.issue_keys:
            raise ValueError('请选择问题来源。')
        if bool(self.source_run_id) != bool(self.source_task_id) or not (self.source_run_id or self.trace_ids):
            raise ValueError('请选择轨迹或指定来源轨迹诊断任务及分析记录。')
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
    for kind in ('discovery', 'improvement'):
        register_reports(router, store, settings, checked, kind)


def register_reports(router, store, settings, checked, kind):
    path = '/' + kind + '-tasks'
    discovery = kind == 'discovery'

    def resolve(body, goal=''):
        if discovery and (body.discovery_id or goal):
            raise HTTPException(422, '请从轨迹诊断结果发起共性挖掘，优化目标在生成建议时填写。')
        return checked(lambda: store.improvement_scope(
            body.source_task_id, body.source_run_id, body.trace_ids, goal, discover=discovery,
            discovery_id=body.discovery_id, issue_keys=body.issue_keys))

    @router.post(path + '/preview')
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

    @router.post(path)
    def create(body: ImprovementCreate):
        if not body.name.strip():
            raise HTTPException(422, '请输入任务名称。')
        config = configuration(body.model_connection_id, body.prompt_language, body.start)
        scope = resolve(body, body.goal.strip())
        task_id = checked(lambda: store.create_improvement(body.name.strip(), config, scope, body.revision, start=body.start))
        if not body.start:
            log_event(kind + '.draft_saved', task_id=task_id, trace_count=scope['included'])
            return {'id': task_id, 'status': 'draft'}
        log_event(kind + '.scheduled', task_id=task_id, report_id=task_id,
                  trace_count=scope['included'], outcome='queued')
        return {'id': task_id, 'status': 'queued'}

    @router.get(path + '/{task_id}')
    def report(task_id: str):
        result = store.improvement_detail(task_id)
        if not result or result['kind'] != kind:
            raise HTTPException(404, '任务不存在。')
        return result

    @router.post(path + '/{task_id}/start')
    def start(task_id: str, body: ImprovementStart):
        original = store.improvement_config(task_id, kind)
        if original is None:
            raise HTTPException(404, '任务不存在。')
        config = configuration(body.model_connection_id, original.get('prompt_language', 'en'))
        checked(lambda: store.start_improvement(task_id, config, restart=body.restart))
        log_event(kind + '.scheduled', task_id=task_id, report_id=task_id, outcome='queued')
        return {'id': task_id, 'status': 'queued'}

    @router.post(path + '/{task_id}/retry')
    def retry(task_id: str):
        config = store.improvement_config(task_id, kind)
        if config is None:
            raise HTTPException(404, '任务不存在。')
        if not run_settings(store, settings, config).ready:
            raise HTTPException(409, '原分析模型不可用，请检查系统设置。')
        checked(lambda: store.retry_improvement(task_id))
        log_event(kind + '.scheduled', task_id=task_id, report_id=task_id, outcome='queued')
        return {'id': task_id, 'status': 'queued'}

    @router.get(path + '/{task_id}/traces/{trace_id}')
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

"""Discover problems from execution evidence and recommend changes for saved groups."""

from typing import Literal

from fastapi import HTTPException
from pydantic import Field, model_validator

from tracelens.storage.cancellation import with_parent
from tracelens.contracts import Contract
from tracelens.trajectories.models import AgentVersion
from tracelens.api.diagnoses import job_detail
from tracelens.api.records import require_job, require_trace
from tracelens.trajectories.snapshots import trace_for_report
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


class DiscoveryScope(Contract):
    agent: str = Field(pattern=r'^[a-f0-9]{64}$')
    agent_version: AgentVersion
    include_raw: bool = Field(default=False, description='保留有效诊断，同时分析可读原文，核验诊断之外的独立偏差。')
    mode: Literal['update', 'rebuild', 'regroup'] = 'update'
    regroup_keys: list[str] = Field(default_factory=list)

    @model_validator(mode='after')
    def check_regroup(self):
        if (self.mode == 'regroup') != bool(self.regroup_keys) or len(set(self.regroup_keys)) != len(self.regroup_keys):
            raise ValueError('局部重分组需要选择当前版本中的问题，且不能重复。')
        return self


class Publish(Contract):
    current_id: str | None


class ReportSettings(Contract):
    revision: str = Field(min_length=64, max_length=64)
    name: str = Field(min_length=1, max_length=100)
    prompt_language: Literal['zh', 'en'] = 'zh'
    model_connection_id: str | None = Field(default=None, min_length=1, max_length=100)
    start: bool = True


class ImprovementCreate(ImprovementScope, ReportSettings):
    goal: str = Field(default='', max_length=1000)


class DiscoveryCreate(DiscoveryScope, ReportSettings):
    pass


def register_improvements(router, store, settings, checked):
    @router.get('/discovery-tasks/options')
    def options(task: str | None = None):
        return store.agent_catalog(task)

    @router.post('/discovery-tasks/{task_id}/publish')
    def publish(task_id: str, body: Publish):
        return checked(lambda: store.publish_discovery(task_id, body.current_id))

    for kind in ('discovery', 'improvement'):
        register_reports(router, store, settings, checked, kind)


def register_reports(router, store, settings, checked, kind):
    path = '/' + kind + '-tasks'
    discovery = kind == 'discovery'

    def resolve(body):
        if discovery:
            return checked(lambda: store.discovery_scope(body.agent, body.agent_version, body.mode, body.regroup_keys,
                                                          include_raw=body.include_raw))
        return checked(lambda: store.improvement_scope(
            body.source_task_id, body.source_run_id, body.trace_ids, getattr(body, 'goal', '').strip(),
            discovery_id=body.discovery_id, issue_keys=body.issue_keys))

    request_type = DiscoveryScope if discovery else ImprovementScope
    create_type = DiscoveryCreate if discovery else ImprovementCreate

    @router.post(path + '/preview')
    def inspect_inputs(body: request_type):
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
    def create(body: create_type):
        if not body.name.strip():
            raise HTTPException(422, '请输入任务名称。')
        scope = resolve(body)
        if body.revision != scope['revision']:
            raise HTTPException(409, '分析范围或证据已变化，请刷新后重新确认。')
        local = discovery and not scope['plan']['model_count']
        if local and not body.start:
            raise HTTPException(409, '无需调用模型，请直接同步版本清单。')
        config = ({'prompt_language': body.prompt_language, 'model': ''} if local else
                  configuration(body.model_connection_id, body.prompt_language, body.start))
        task_id = checked(lambda: store.create_improvement(body.name.strip(), config, scope, body.revision, start=body.start))
        if local:
            return {'id': task_id, 'status': 'completed', 'reused': task_id == scope['plan']['base_id']}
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
        return with_parent(store, result)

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
        reviews = [r for r in store.reviews(job_id, include_history=True) if r['id'] == record.get('review_id')]
        job = job_detail(store, job_id, reviews=reviews)
        if job['trace_id'] != trace_id:
            raise HTTPException(404, '证据与原诊断不匹配。')
        job['read_only'] = True
        trace = with_analysis_business(require_trace(store, trace_id), job)
        trace = trace_for_report(trace, require_job(store, job_id).get('result'))
        return {'trace': trace_with_source_summary(trace), 'job': job, 'name': result['name'], 'step': record['step']}

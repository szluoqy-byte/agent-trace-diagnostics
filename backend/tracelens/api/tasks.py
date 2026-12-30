import json
from collections import Counter
from typing import Literal
from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import Field, model_validator
from tracelens.contracts import Contract
from tracelens.api.improvements import register_improvements
from tracelens.api.full_analysis import register_full_analysis
from tracelens.api.inspections import register_inspections
from tracelens.api.quality import register_quality
from tracelens.quality.standards import agent_key
from tracelens.trajectories.models import AgentVersion, OutcomeDeviation, Trajectory, trajectory_format
from tracelens.trajectories.sources import trace_with_source_summary
from tracelens.storage.cancellation import cancel_task, with_parent
from tracelens.workflows.queue_io import storage_call
from tracelens.storage.deletion import DeleteSelection
from tracelens.storage.versions import task_versions
from tracelens.trajectories.ingest import (
    MAX_FILE_BYTES, MAX_IMPORT_FILES, MAX_IMPORT_TRACES, UploadBatch, UploadLimit, fingerprint,
)
from tracelens.trajectories.identity import has_source
from tracelens.trajectories.registry import adapter_for, workbench_format_error
from tracelens.observability import log_event
from tracelens.model_runtime.execution import selected_execution, snapshot, run_settings
from tracelens.evaluation.samples import load_official_samples
from tracelens.model_runtime.prompt_language import normalize_prompt_language
from tracelens.diagnosis.modes import DEFAULT_MODE, DiagnosisMode
from tracelens.trajectories.snapshots import trace_for_report
from tracelens.storage.business_results import with_analysis_business


class ConfirmImport(Contract):
    preview_id: str = Field(min_length=1, max_length=100)
    agent_versions: dict[str, AgentVersion] = Field(default_factory=dict, max_length=50)


class TaskCreate(Contract):
    name: str = Field(min_length=1, max_length=100)
    agent: str = Field(default='', max_length=100)
    version: str = Field(default='', max_length=80)
    goal: str = Field(default='', max_length=3000)
    prompt_language: Literal['en', 'zh'] = 'en'
    diagnosis_mode: DiagnosisMode = DEFAULT_MODE
    model_connection_id: str | None = Field(default=None, min_length=1, max_length=100)
    preview_id: str | None = None
    agent_versions: dict[str, AgentVersion] = Field(default_factory=dict, max_length=500)
    source_task_id: str | None = None
    trace_ids: list[str] | None = Field(default=None, min_length=1, max_length=500)
    inspection_task_id: str | None = Field(default=None, min_length=1, max_length=100)
    excluded_files: list[str] = Field(default_factory=list, max_length=50)
    unknown_outcome: Literal['', 'failed', 'succeeded'] = ''
    unknown_outcome_deviation: OutcomeDeviation = ''
    start: bool = False
    reject_active: bool = False
    auto_feedback: bool = Field(default=False, exclude=True, deprecated=True)

    @model_validator(mode="after")
    def check_deviation(self):
        if self.agent_versions and not self.preview_id:
            raise ValueError('仅新上传的轨迹可在此设置版本，已有轨迹请在轨迹库调整。')
        if self.inspection_task_id and not self.trace_ids:
            raise ValueError('从质检新建诊断时请选择已采纳的轨迹。')
        if self.unknown_outcome_deviation and (not self.preview_id or self.unknown_outcome != 'failed'):
            raise ValueError('仅支持为本次上传中标为业务失败的未知轨迹填写偏差分析')
        return self


class RunCreate(Contract):
    auto_feedback: bool = Field(default=False, exclude=True, deprecated=True)
    diagnosis_mode: DiagnosisMode | None = None
    model_connection_id: str | None = Field(default=None, min_length=1, max_length=100)


class RunAction(Contract):
    action: Literal['pending', 'retry_failed', 'diagnose', 'feedback']
    trace_ids: list[str] | None = Field(default=None, min_length=1, max_length=500)


class BatchReview(Contract):
    trace_ids: list[str] = Field(min_length=1, max_length=500)
    decision: Literal['confirmed', 'rejected', 'reset']
    notes: str = Field(default='', max_length=5000)


def summary(rows):
    counts = Counter(row['diagnosis'] for row in rows)
    counts.update(total=len(rows), business_failed=sum(r['outcome']=='failed' for r in rows),
                  business_succeeded=sum(r['outcome']=='succeeded' for r in rows),
                  reviewed=sum(r.get('review_status') in {'confirmed','modified','rejected'} for r in rows),
                  review_confirmed=sum(r.get('review_status') in {'confirmed','modified'} for r in rows),
                  review_waived=sum(r.get('review_status')=='waived' for r in rows),
                  review_pending=sum(r['diagnosis']=='completed' and not r.get('review_status') for r in rows))
    if counts['running'] or counts['queued']:
        status = 'running'
    elif counts['cancelled']:
        status = 'cancelled'
    elif counts['completed']==len(rows) and rows:
        status = 'completed'
    elif counts['completed']:
        status = 'partial'
    elif counts['failed']:
        status = 'failed'
    else:
        status = 'pending'
    categories = Counter(r.get('category') for r in rows if r['diagnosis']=='completed' and r.get('critical_step') is not None and r.get('category'))
    return {'counts': dict(counts), 'status': status, 'categories': [{'name': k, 'count': v} for k,v in categories.most_common()]}


def filter_rows(rows, search='', diagnosis='all', business='all', review='all', category='all'):
    if diagnosis not in {'all','pending','queued','running','completed','failed','cancelled'} or business not in {'all','failed','succeeded','unknown'} or review not in {'all','pending','human','confirmed','modified','rejected','waived','not_applicable'}:
        raise HTTPException(422, '无效筛选条件')

    def matches_review(row):
        status = row.get('review_status')
        if review == 'pending':
            return row['diagnosis'] == 'completed' and not status
        if review == 'human':
            return status in {'confirmed', 'modified'}
        return review == 'all' or status == review

    return [r for r in rows if (not search or search.lower() in f"{r['title']} {r['id']} {r['task_id']} {r['source']} {r.get('agent_name') or ''}".lower())
            and (diagnosis=='all' or r['diagnosis']==diagnosis)
            and (business=='all' or r['outcome']==business)
            and matches_review(r)
            and (category=='all' or r.get('category')==category)]


def attach_task_routes(app, store, settings, job_view, queue):
    router = APIRouter(prefix='/api')

    def require_task(task_id):
        task = store.task(task_id)
        if not task or task['kind'] != 'diagnosis':
            raise HTTPException(404, '轨迹诊断任务不存在')
        return task

    def require_run(task_id, run_id, *, writable=False):
        require_task(task_id)
        runs = store.runs(task_id)
        run = next((r for r in runs if r['id']==run_id), None)
        if not run:
            raise HTTPException(404, '该分析记录不属于当前任务')
        if writable and run_id!=runs[0]['id']:
            raise HTTPException(409, '历史分析记录只读，请切换到最新分析')
        return run

    def checked(call):
        try:
            return call()
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    register_improvements(router, store, settings, checked)
    register_full_analysis(router, store, settings, checked)
    register_inspections(router, store, settings, checked)
    register_quality(router, store, checked)

    def inputs(task_id):
        return [dict(id=t['id'], **{k: t['data'][k] for k in ('title','task_id','source','kind','outcome','dataset')},
                     input_format=trajectory_format(t['data']), agent_name=(t['data'].get('agent_identity') or {}).get('name'),
                     agent_version=t['data'].get('agent_version', ''),
                     steps=len(t['data']['messages']), diagnosis='pending', position=index) for index,t in enumerate(store.task_inputs(task_id))]

    def task_view(task):
        runs = store.runs(task['id'], latest_only=True)
        current = runs[0] if runs else None
        rows = store.run_rows(current['id']) if current else inputs(task['id'])
        totals = summary(rows)
        agents = dict.fromkeys(r['agent_name'] for r in rows if r.get('agent_name'))
        return {**{key: value for key, value in task.items() if key != 'draft_auto_feedback'},
                'agent_names': ' '.join(agents), 'agent_count': len(agents), 'agent_versions': task_versions(rows),
                'runs': [{**current, **totals, 'read_only': False}] if current else [],
                'latest_run_id': current['id'] if current else None,
                'input_count': len(rows), 'formats': sorted({r['input_format'] for r in rows}),
                **totals, 'status': totals['status'] if current else 'draft'}

    def stage_preview(files):
        token = store.save_preview(files)
        seen, rows, duplicates = set(), [], 0
        for file in files:
            for value in file['traces']:
                trajectory = Trajectory.model_validate(value)
                digest = fingerprint(trajectory)
                if digest in seen:
                    duplicates += 1
                seen.add(digest)
                verdicts = {}
                if trajectory.outcome == 'unknown':
                    verdicts = {outcome: digest if has_source(trajectory) else fingerprint(
                        trajectory.model_copy(update={'outcome': outcome})) for outcome in ('failed', 'succeeded')}
                rows.append({'id': digest, 'file_id': file['id'], 'title': trajectory.title,
                             'task_id': trajectory.task_id, 'outcome': trajectory.outcome,
                             'fingerprints': verdicts, 'agent_version': trajectory.agent_version,
                             'agent': agent_key(value.get('agent_identity')),
                             'agent_name': (value.get('agent_identity') or {}).get('name') or '未识别 Agent',
                             'steps': len(trajectory.messages), 'input_format': trajectory_format(value)})
        return {'id': token, 'agents': store.agent_catalog(), 'files': [{k:v for k,v in f.items() if k!='traces'} for f in files], 'rows': rows, 'duplicates': duplicates}

    @router.post('/import/preview')
    async def preview_import(files: list[UploadFile] = File(...)):
        if len(files) > MAX_IMPORT_FILES:
            raise HTTPException(413, f'每次最多上传 {MAX_IMPORT_FILES} 个文件')
        results = []
        batch = UploadBatch(settings.archive_import_max_bytes, max_traces=500)
        for index,file in enumerate(files):
            content = await file.read(MAX_FILE_BYTES + 1)
            parsed, errors = [], []
            try:
                parsed = batch.parse(content, file.filename or 'trajectory.json')
                if not parsed:
                    errors.append('文件中没有可用轨迹')
            except UploadLimit as exc:
                log_event("trace.import_rejected", level="WARNING", file_count=len(files), error_type=type(exc).__name__)
                raise HTTPException(413, str(exc)) from exc
            except ValueError as exc:
                errors.append(str(exc))
            values = [t.preview_data() for t in parsed]
            results.append({'id': str(index), 'name': file.filename or 'trajectory.json', 'errors': errors,
                            'count': len(parsed), 'formats': sorted({trajectory_format(value) for value in values}),
                            'traces': values})
        invalid = sum(bool(file["errors"]) for file in results)
        log_event("trace.import_preview", level="WARNING" if invalid else "INFO", file_count=len(files),
                  trace_count=batch.count, request_bytes=batch.total, invalid_file_count=invalid)
        return stage_preview(results)

    def confirmed_traces(token, versions, excluded=(), *, official=False):
        files = store.preview(token)
        if files is None:
            raise HTTPException(409, '上传校验已过期，请重新选择文件')
        if not set(excluded) <= {f['id'] for f in files}:
            raise HTTPException(422, '排除的文件不存在')
        seen = {}
        for file in files:
            if file['id'] in excluded:
                continue
            if file['errors']:
                raise HTTPException(422, '请修正或排除有格式错误的文件')
            for value in file['traces']:
                if trajectory_format(value) == 'messages' and not (
                        official and settings.enable_validation_data and file['id'] == 'official'):
                    raise HTTPException(422, workbench_format_error())
                trace = Trajectory.model_validate(value)
                try:
                    adapter = adapter_for(trace)
                    if adapter and adapter.validate_import:
                        adapter.validate_import(trace)
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
                key = fingerprint(trace)
                trace.agent_version = versions.get(key, trace.agent_version)
                if key in seen and seen[key] != trace.agent_version:
                    raise HTTPException(409, '重复轨迹指定了不同的 Agent 版本，请核对后重试。')
                seen[key] = trace.agent_version
                yield trace
        if versions.keys() - seen.keys():
            raise HTTPException(422, '版本设置包含本次导入范围外的轨迹，请重新选择文件。')

    @router.post('/import/confirm')
    def confirm_import(body: ConfirmImport):
        traces = list(confirmed_traces(body.preview_id, body.agent_versions))
        if not 1 <= len(traces) <= MAX_IMPORT_TRACES:
            raise HTTPException(422, f'每次可导入 1 至 {MAX_IMPORT_TRACES} 条轨迹')
        result = checked(lambda: store.import_traces(traces, details=True))
        log_event("trace.imported", trace_count=len(traces))
        return result

    @router.post('/import/samples/preview')
    def preview_samples():
        if not settings.enable_validation_data:
            raise HTTPException(404, '当前工作区未启用评测数据导入')
        try:
            traces = load_official_samples(settings.data_dir/'sources')
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(409, '请先运行 scripts/fetch_samples.py 下载官方测试集') from exc
        return stage_preview([{'id':'official','name':'公开评测数据','errors':[], 'count':len(traces), 'formats':['messages'], 'traces':[t.preview_data() for t in traces]}])

    @router.get('/tasks')
    def tasks(kind: Literal['diagnosis', 'failure_patterns', 'discovery', 'improvement', 'inspection', 'full', 'all']='diagnosis'):
        result = []
        summaries = store.improvement_summaries() if kind in ('improvement', 'discovery', 'all') else {}
        inspections = store.inspection_summaries() if kind in ('inspection', 'all') else {}
        full = store.full_summaries() if kind in ('full', 'all') else {}
        for task in store.tasks(kind):
            if task['kind'] == 'full':
                if info := full.get(task['id']):
                    result.append({**task, **info})
                continue
            if task['kind'] == 'inspection':
                if info := inspections.get(task['id']):
                    result.append({**{k: v for k, v in task.items() if k not in ('diagnosis_mode', 'draft_auto_feedback')},
                                   **info})
                continue
            if task['kind'] in ('improvement', 'discovery'):
                if info := summaries.get(task['id']):
                    result.append({**task, **info, 'counts': {}, 'runs': []})
                continue
            if task['kind'] == 'diagnosis':
                result.append(task_view(task))
            else:
                runs = store.pattern_runs(task['id'])
                if not runs:
                    continue
                latest = runs[0]
                result.append({**task, 'input_count': latest['selected'], 'status': 'completed',
                               'counts': {'eligible': latest['eligible'], 'repeated': latest['repeated']},
                               'runs': runs})
        return result

    @router.get('/tasks/{task_id}')
    def task(task_id: str):
        detail = task_view(require_task(task_id))
        if detail['latest_run_id']:
            discovery = store.discovery_for_run(detail['latest_run_id'])
            if discovery:
                detail['discovery'] = discovery
        return with_parent(store, detail)

    @router.post('/tasks/{task_id}/cancel')
    async def cancel(task_id: str, run_id: str | None = None):
        try:
            result = await storage_call(cancel_task, store, task_id, run_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        queue.wake()
        log_event('task.cancelled', task_id=task_id, run_id=run_id)
        return result

    @router.delete('/tasks/{task_id}')
    def delete_task(task_id: str):
        try:
            checked(lambda: store.delete_task(task_id))
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {'deleted': True}

    @router.post('/tasks/batch-delete')
    def delete_tasks(body: DeleteSelection):
        result = store.delete_tasks(body.ids)
        log_event("task.batch_deleted", completed_count=len(result["deleted_ids"]), failed_count=len(result["skipped"]))
        return result

    def validate_inputs(traces, *, start, execution):
        if not traces or len(traces)>500:
            raise HTTPException(422, '每个任务需要 1–500 条轨迹')
        if not settings.enable_validation_data and any(t.kind == 'demo' for t in traces):
            raise HTTPException(422, '历史合成轨迹仅供查看，请选择待诊断的轨迹')
        if any(t.outcome=='unknown' for t in traces):
            raise HTTPException(422, '请补齐未知业务结果后保存任务，不会自动将未知项视为失败')
        if start:
            blocked = next((t for t in traces if t.outcome == 'failed' and t.linear_error), None)
            if blocked:
                raise HTTPException(422, f'「{blocked.title}」{blocked.linear_error}')
        if start and any(t.kind!='demo' for t in traces) and not execution.ready:
            raise HTTPException(409, '请选择可用的诊断模型，或先保存草稿。')

    @router.post('/tasks')
    def create_task(body: TaskCreate):
        if not body.name.strip() or sum(bool(v) for v in (body.preview_id,body.source_task_id,body.trace_ids))!=1:
            raise HTTPException(422, '请填写任务名称，并选择一种数据来源')
        trace_ids, traces = None, []
        if body.preview_id:
            by_digest = {}
            for t in confirmed_traces(body.preview_id, body.agent_versions, body.excluded_files, official=True):
                if t.outcome=='unknown' and body.unknown_outcome:
                    t.outcome = body.unknown_outcome
                    t.outcome_deviation = body.unknown_outcome_deviation
                digest = fingerprint(t)
                existing = by_digest.get(digest)
                if existing and {existing.outcome, t.outcome} == {'failed', 'succeeded'}:
                    raise HTTPException(409, '重复轨迹的业务结果不一致，请核对或排除相应文件。')
                if (existing and existing.outcome_deviation and t.outcome_deviation
                        and existing.outcome_deviation != t.outcome_deviation):
                    raise HTTPException(409, '重复轨迹的业务结果偏差分析不一致，请核对或排除相应文件。')
                if (existing is None or existing.outcome == 'unknown'
                        or (t.outcome_deviation and not existing.outcome_deviation)):
                    by_digest[digest] = t
            traces = list(by_digest.values())
        else:
            if body.source_task_id:
                require_task(body.source_task_id)
                trace_ids = [t['id'] for t in store.task_inputs(body.source_task_id)]
            else:
                trace_ids = list(dict.fromkeys(body.trace_ids))
            for trace_id in trace_ids:
                trace = store.trace(trace_id)
                if not trace:
                    raise HTTPException(404, '复用的轨迹不存在')
                traces.append(Trajectory.model_validate(trace['data']))
        execution, connection_id = checked(lambda: selected_execution(store, settings, body.model_connection_id))
        validate_inputs(traces, start=body.start, execution=execution)
        fields = {**body.model_dump(), 'name': body.name.strip(),
                  'prompt_language': normalize_prompt_language(body.prompt_language)}
        config = snapshot(execution, connection_id, body.prompt_language, body.diagnosis_mode) if body.start else None
        task_id, run_id = checked(lambda: store.create_task(
            fields, traces=traces, trace_ids=trace_ids, config=config,
            reject_active=body.reject_active and bool(body.trace_ids),
        ))
        log_event("task.created", task_id=task_id, run_id=run_id, trace_count=len(traces),
                  outcome="queued" if run_id else "draft", diagnosis_mode=body.diagnosis_mode,
                  connection_id=connection_id)
        return {'task_id':task_id, 'run_id':run_id}

    @router.post('/tasks/{task_id}/runs')
    def start_run(task_id: str, body: RunCreate):
        task = require_task(task_id)
        preferred_model = body.model_connection_id or task['model_connection_id']
        execution, connection_id = checked(lambda: selected_execution(store, settings, preferred_model))
        traces = [Trajectory.model_validate(t['data']) for t in store.task_inputs(task_id, frozen=True)]
        validate_inputs(traces, start=True, execution=execution)
        mode = body.diagnosis_mode or task['diagnosis_mode']
        config = snapshot(execution, connection_id, task['prompt_language'], mode)
        run_id = checked(lambda: store.start_run(task_id, config,
                                                model_connection_id=body.model_connection_id))
        log_event("task.run_scheduled", task_id=task_id, run_id=run_id, trace_count=len(traces),
                  diagnosis_mode=mode, connection_id=connection_id)
        return {'run_id':run_id}

    def trace_scope(task_id, run_id):
        if run_id == 'draft':
            require_task(task_id)
            return None, inputs(task_id), True
        run = require_run(task_id, run_id)
        runs = store.runs(task_id, latest_only=True)
        if not runs:
            raise HTTPException(404, '分析任务不存在')
        return run, store.run_rows(run_id), runs[0]['id'] != run_id

    def trace_in_scope(trace_id, run_id, job_id):
        trace = store.trace(trace_id)
        if job_id:
            job = store.job(job_id)
            return trace_for_report(with_analysis_business(trace, job), job.get('result'))
        if run_id != 'draft':
            return with_analysis_business(trace, store.run_business_input(run_id, trace_id) or {})
        return trace

    @router.get('/tasks/{task_id}/runs/{run_id}/traces')
    def list_traces(task_id: str, run_id: str, page: int=Query(1,ge=1), page_size: int=Query(10,ge=1,le=50),
                    search: str='', diagnosis: str='all', business: str='all', review: str='all', category: str='all',
                    selection: bool=False):
        if page_size not in {10,20,50}:
            raise HTTPException(422, '每页条数仅支持 10、20、50')
        run, all_rows, read_only = trace_scope(task_id, run_id)
        rows = filter_rows(all_rows, search, diagnosis, business, review, category)
        if selection:
            return {'items': [r['id'] for r in rows]}
        pages = max(1,(len(rows)+page_size-1)//page_size)
        page = min(page,pages)
        return {'items': rows[(page-1)*page_size:page*page_size], 'total':len(rows),'page':page,'page_size':page_size,'pages':pages,
                'run':run, 'read_only':read_only, **summary(all_rows)}

    @router.get('/tasks/{task_id}/runs/{run_id}/traces/{trace_id}')
    def trace_detail(task_id: str, run_id: str, trace_id: str, search: str='', diagnosis: str='all', business: str='all', review: str='all', category: str='all'):
        run, rows, read_only = trace_scope(task_id, run_id)
        row = next((r for r in rows if r['id']==trace_id),None)
        if row is None:
            raise HTTPException(404, '轨迹不属于当前分析记录')
        filtered = filter_rows(rows,search,diagnosis,business,review,category)
        ids = [r['id'] for r in filtered]
        index = ids.index(trace_id) if trace_id in ids else -1
        previous = next((r['id'] for r in reversed(filtered) if r['position']<row['position']),None)
        following = next((r['id'] for r in filtered if r['position']>row['position']),None)
        trace = trace_in_scope(trace_id, run_id, row.get('job_id'))
        return {'trace':trace_with_source_summary(trace), 'job':job_view(row['job_id']) if row.get('job_id') else None,
                'attempts':store.item_attempts(run_id,trace_id) if run else [], 'read_only':read_only,
                'navigation':{'index':index,'total':len(ids),'previous_id':previous,'next_id':following}}

    @router.post('/tasks/{task_id}/runs/{run_id}/actions')
    def actions(task_id: str, run_id: str, body: RunAction):
        run = require_run(task_id,run_id,writable=True)
        if body.action == 'feedback':
            raise HTTPException(410, '单条改进建议已停止生成，请使用任务改进建议。')
        rows = store.run_rows(run_id)
        selected = body.trace_ids if body.trace_ids is not None else [r['id'] for r in rows]
        if not set(selected)<={r['id'] for r in rows}:
            raise HTTPException(422, '所选轨迹不属于当前分析记录')
        statuses = {'pending': {'pending'}, 'retry_failed': {'failed'}, 'diagnose': {'pending', 'failed'}}
        chosen = [r for r in rows if r['id'] in selected and r['diagnosis'] in statuses[body.action]]
        if not settings.enable_validation_data and any(r['kind'] == 'demo' for r in chosen):
            raise HTTPException(422, '历史合成轨迹仅供查看，请选择待诊断的轨迹')
        if any(r['outcome'] == 'unknown' for r in chosen):
            raise HTTPException(422, '所选范围含未声明业务结果的轨迹，请先补齐结果')
        if any(r['kind']!='demo' for r in chosen):
            execution = run_settings(store, settings, run['config'])
            if not execution.ready:
                raise HTTPException(409, '本次分析使用的模型配置不可用，请使用当前默认模型重新分析')
        jobs = checked(lambda:store.enqueue_items(run_id,selected,body.action))
        log_event("task.jobs_scheduled", task_id=task_id, run_id=run_id, operation=body.action,
                  trace_count=len(jobs))
        return {'enqueued':len(jobs),'job_ids':jobs,'skipped':[]}

    @router.post('/tasks/{task_id}/runs/{run_id}/reviews')
    def batch_review(task_id: str, run_id: str, body: BatchReview):
        require_run(task_id, run_id, writable=True)
        try:
            return checked(lambda: store.batch_review(run_id, body.trace_ids, body.decision, body.notes.strip()))
        except LookupError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get('/tasks/{task_id}/runs/{run_id}/improvements')
    def improvements(task_id: str, run_id: str, report_id: str | None = None):
        require_run(task_id, run_id)
        result = store.task_improvements(run_id, report_id)
        if report_id and not result['report']:
            raise HTTPException(404, '改进建议不属于本轮分析')
        return result

    @router.post('/tasks/{task_id}/runs/{run_id}/improvements')
    def create_improvement(task_id: str, run_id: str):
        run = require_run(task_id, run_id, writable=True)
        task = require_task(task_id)
        snapshot = store.task_improvement_snapshot(run_id, task['goal'])
        execution = run_settings(store, settings, run['config'])
        if snapshot['agents'] and not execution.ready:
            raise HTTPException(409, '本轮使用的模型连接不可用，请检查系统设置。')
        report = checked(lambda: store.enqueue_task_improvement(task_id, run_id, execution.model, snapshot))
        log_event("improvement.scheduled", task_id=task_id, run_id=run_id, report_id=report['id'],
                  outcome=report['status'])
        return report

    @router.get('/tasks/{task_id}/runs/{run_id}/export')
    def export(task_id: str, run_id: str, trace_id: list[str] | None=Query(None)):
        run = require_run(task_id,run_id)
        rows = store.run_rows(run_id)
        if trace_id is not None and (not trace_id or not set(trace_id)<={r['id'] for r in rows}):
            raise HTTPException(422, '导出范围包含其他任务的轨迹')
        items = []
        for row in rows:
            if trace_id is not None and row['id'] not in trace_id:
                continue
            trace = trace_in_scope(row['id'], run_id, row['job_id'])
            items.append({'trace':trace_with_source_summary(trace, for_export=True), 'job':job_view(row['job_id']) if row['job_id'] else None,
                          'attempts':[{'job':job_view(a['id']),'feedback_history':store.feedback_history(a['id'])} for a in store.item_attempts(run_id,row['id'])]})
        payload = {'schema_version':1,'task':require_task(task_id),'analysis':run,'trajectories':items}
        return Response(json.dumps(payload,ensure_ascii=False,indent=2), media_type='application/json',
                        headers={'Content-Disposition':f'attachment; filename="tianluo-diagnosis-task-{task_id[:8]}-run-{run["number"]}.json"'})

    app.include_router(router)

"""Diagnosis attempts, reviews, feedback and report exports."""

import json

from fastapi import HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import Field

from tracelens.contracts import Contract, Review
from tracelens.diagnosis.engines.trace import ANALYSIS_KIND as PROCESS_QUALITY
from tracelens.trajectories.snapshots import analysis_messages, trace_for_report
from tracelens.diagnosis.review_policy import active_reviews, job_review_status, review_reasons, valid_review_step
from tracelens.diagnosis.synthesis import project_synthesis, review_target
from tracelens.model_runtime.execution import active_execution, job_settings, snapshot
from tracelens.diagnosis.reporting import markdown_report
from tracelens.trajectories.sources import trace_with_source_summary
from tracelens.storage.business_results import with_analysis_business
from tracelens.observability import log_event

from .records import require_job, require_trace, write_or_conflict


class BatchRequest(Contract):
    trace_ids: list[str] = Field(min_length=1, max_length=50)
    mode: str = "live"


def public_report(report):
    if not report or "input_snapshot" not in report:
        return report
    snapshot = report["input_snapshot"]
    return {**{key: value for key, value in report.items() if key != "input_snapshot"},
            "input_projection": {key: value for key, value in snapshot.items() if key != "messages"}}


def job_detail(store, job_id: str, *, library_view=False, reviews=None):
    current = require_job(store, job_id)
    try:
        store.assert_job_writable(job_id)
        read_only = False
    except ValueError:
        read_only = True
    if reviews is None:
        reviews = store.reviews(job_id)
    result = current.get('result')
    messages = None
    if result and result.get('comparison'):
        trace = with_analysis_business(require_trace(store, current['trace_id']), current)['data']
        messages = analysis_messages(trace, result)
        result = project_synthesis(result, step_count=len(messages), outcome=trace['outcome'])
    status = job_review_status(current, reviews, messages=messages)
    reasons = []
    if current['status'] == 'completed' and result and not status:
        reasons = review_reasons(current['result'], messages=messages)
    return {**current, 'result': public_report(result), 'reviews': reviews, 'review_status': status,
            'review_reasons': reasons,
            'feedback': store.completed_feedback(job_id),
            'read_only': read_only, 'business_outdated': library_view and store.job_business_outdated(job_id)}


def attach_diagnosis_routes(app, store, settings):
    @app.get("/api/jobs")
    def jobs():
        rows = []
        for job in store.jobs():
            feedback = store.completed_feedback(job['id'])
            rows.append({**{k: v for k, v in job.items() if k not in {'result', 'business_input'}},
                         'engine_version': (job.get('result') or {}).get('engine_version'),
                         'feedback': {k: v for k, v in feedback.items() if k != 'result'} if feedback else None})
        return rows

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        return job_detail(store, job_id)

    @app.get('/api/trace-library/{trace_id}/diagnosis')
    def library_diagnosis(trace_id: str, job_id: str | None = Query(default=None, max_length=100)):
        context = store.trace_library_diagnosis(trace_id, job_id)
        if context is None:
            raise HTTPException(404, '轨迹不存在')
        selected = context['selected']
        if job_id and not selected:
            raise HTTPException(404, '此分析记录已清理或不属于当前轨迹。')
        trace = require_trace(store, trace_id)
        if selected:
            trace = trace_for_report(trace, require_job(store, selected['job_id']).get("result"))
        return {**context, 'trace': trace_with_source_summary(trace),
                'job': job_detail(store, selected['job_id'], library_view=True) if selected else None}

    @app.post('/api/jobs/{job_id}/feedback', include_in_schema=False)
    @app.post('/api/jobs/{job_id}/feedback/regenerate', include_in_schema=False)
    def retired_feedback(job_id: str):
        require_job(store, job_id)
        raise HTTPException(410, '单条改进建议已停止生成，请使用任务改进建议。')

    @app.get('/api/jobs/{job_id}/feedback/export')
    def export_feedback(job_id: str):
        require_job(store, job_id)
        feedback = store.completed_feedback(job_id)
        if not feedback:
            raise HTTPException(404, '没有可导出的历史单条建议。')
        result = feedback['result']
        report = result.get('official_report', result)
        return Response(json.dumps(report, ensure_ascii=False, indent=2), media_type='application/json',
                        headers={'Content-Disposition': f'attachment; filename="tianluo-diagnosis-feedback-{job_id[:8]}.json"'})

    @app.post("/api/jobs")
    def enqueue(body: BatchRequest):
        if body.mode != "live" and not (settings.enable_validation_data and body.mode == "demo"):
            raise HTTPException(422, "无效诊断模式")
        execution, connection_id = active_execution(store, settings)
        if body.mode == "live" and not execution.ready:
            raise HTTPException(409, "尚未配置默认诊断模型，请前往系统设置")
        for trace_id in body.trace_ids:
            trace = require_trace(store, trace_id)
            if trace["data"]["kind"] == "demo" and not settings.enable_validation_data:
                raise HTTPException(422, "历史合成轨迹仅供查看，请选择待诊断的轨迹")
            if body.mode == "demo" and trace["data"]["kind"] != "demo":
                raise HTTPException(422, "公开和业务轨迹必须使用真实模型诊断")
            if body.mode == "live" and trace["data"]["outcome"] == "unknown":
                raise HTTPException(422, "轨迹缺少业务结果，请重新导入并标记为业务成功或业务失败")
            if trace["data"]["outcome"] == "failed" and trace["data"].get("linear_error"):
                raise HTTPException(422, trace["data"]["linear_error"])
        frozen = snapshot(execution, connection_id) if body.mode == "live" else None
        jobs = [write_or_conflict(lambda: store.enqueue(t, body.mode, config=frozen)) for t in dict.fromkeys(body.trace_ids)]
        for job in jobs:
            log_event("job.scheduled", job_id=job["id"], trace_id=job["trace_id"], outcome=job["status"])
        return {"jobs": jobs}

    @app.post("/api/jobs/{job_id}/retry")
    def retry(job_id: str):
        job = require_job(store, job_id)
        write_or_conflict(lambda:store.assert_job_writable(job_id))
        if job["status"] != "failed":
            raise HTTPException(409, "仅失败任务可重试")
        if job["mode"] == "demo" and not settings.enable_validation_data:
            raise HTTPException(409, "该历史诊断不可重试")
        execution = job_settings(store, settings, job_id)
        if job["mode"] == "live" and not execution.ready:
            raise HTTPException(409, "原诊断使用的模型配置不可用，请使用当前默认模型重新分析")
        # New job preserves failed-stage artifacts and the audit trail.
        with store.connect() as db:
            mapping = db.execute('SELECT run_id FROM run_attempts WHERE job_id=?', (job_id,)).fetchone()
        if mapping:
            ids = write_or_conflict(lambda:store.enqueue_items(mapping['run_id'], [job['trace_id']], 'retry_failed'))
            if not ids:
                raise HTTPException(409, '该请求已被重试或已不再处于失败状态')
            next_job = store.job(ids[0])
        else:
            frozen = (store.job_config(job_id) or snapshot(execution)) if job["mode"] == "live" else None
            next_job = write_or_conflict(lambda: store.enqueue(job["trace_id"], job["mode"], config=frozen, retry_of=job_id))
        log_event("job.retried", job_id=next_job["id"], previous_job_id=job_id, trace_id=job["trace_id"],
                  run_id=mapping["run_id"] if mapping else None)
        return next_job

    @app.post('/api/jobs/{job_id}/regenerate')
    def regenerate(job_id: str):
        current = require_job(store, job_id)
        trace = with_analysis_business(require_trace(store, current['trace_id']), current)['data']
        if trace['outcome'] == 'unknown':
            raise HTTPException(422, '轨迹缺少业务结果，请先补齐结果')
        if trace['outcome'] == 'failed' and trace.get('linear_error'):
            raise HTTPException(422, trace['linear_error'])
        if not job_settings(store, settings, job_id).ready:
            raise HTTPException(409, '原诊断使用的模型配置不可用，请使用当前默认模型重新分析')
        new_id = write_or_conflict(lambda:store.regenerate_attempt(job_id))
        log_event("job.regenerated", job_id=new_id, previous_job_id=job_id, trace_id=current["trace_id"])
        return require_job(store, new_id)

    @app.post("/api/jobs/{job_id}/reviews")
    def review(job_id: str, body: Review):
        job = require_job(store, job_id)
        write_or_conflict(lambda:store.assert_job_writable(job_id))
        if job["status"] != "completed":
            raise HTTPException(409, "请等待诊断完成后复核")
        if (job["result"] or {}).get("analysis_kind") == PROCESS_QUALITY:
            raise HTTPException(409, "过程质量评估不适用关键失败步骤复核")
        if body.decision == "rejected" and body.critical_step is not None:
            raise HTTPException(422, "驳回结论时关键步骤应留空")
        trace = with_analysis_business(require_trace(store, job["trace_id"]), job)["data"]
        original, algorithm = review_target(job["result"], step_count=len(trace["messages"]), outcome=trace["outcome"])
        if not valid_review_step(body.critical_step, trace["messages"], algorithm):
            raise HTTPException(422, "关键步骤必须是轨迹中的可诊断消息")
        if body.decision == "confirmed" and any(getattr(body, k) != original[k] for k in ("critical_step", "category", "summary")):
            raise HTTPException(422, "结论有变动时请选择修改结论")
        write_or_conflict(lambda:store.add_review(job_id, body.model_dump()))
        return {"reviews": store.reviews(job_id)}

    @app.get("/api/jobs/{job_id}/artifacts/{stage}")
    def artifact(job_id: str, stage: str):
        job = require_job(store, job_id)
        result = job.get("result") or {}
        engines = result.get("engine_runs") or {}
        algorithms = {"trajdebug": "TrajDebug", "agentdebugx": "AgentDebugX", "chief": "CHIEF"}
        if stage in algorithms:
            report = result if result.get("algorithm") == algorithms[stage] else (engines.get(stage) or {}).get("report")
            if not report or not report.get('official_output'):
                raise HTTPException(404, f"{algorithms[stage]} 原始报告不存在")
            output = report["official_output"]
            if stage == "agentdebugx":
                output = {"detection": report.get("engine_detection"), "diagnosis": output}
            return JSONResponse(output, headers={"Content-Disposition": f'attachment; filename="{stage}-{job_id}.json"'})
        run_id = (result.get("provenance", {}).get("run_id")
                  or (engines.get('trajdebug') or {}).get('provenance', {}).get('run_id', ''))
        names = {"stage_a": "input_stage_a.json", "stage_b": "input_stage_b.json", "phase1": "input_stage_c_phase1.json",
                 "phase2": "input_stage_c_phase2.json", "final": "input_final.json"}
        if stage not in names or not isinstance(run_id, str) or len(run_id) != 32 or any(c not in "0123456789abcdef" for c in run_id):
            raise HTTPException(404, "阶段产物不存在")
        path = settings.data_dir / "trajdebug" / "runs" / run_id / names[stage]
        if not path.is_file():
            raise HTTPException(404, "该阶段尚未产出结果")
        return FileResponse(path, media_type="application/json", filename=names[stage])

    @app.get("/api/jobs/{job_id}/export")
    def export(job_id: str, format: str = "json"):
        job = require_job(store, job_id)
        if job["status"] != "completed":
            raise HTTPException(409, "请等待诊断完成后导出")
        trace = with_analysis_business(require_trace(store, job["trace_id"]), job)
        trace = trace_for_report(trace, job["result"])
        review_history = store.reviews(job_id, include_history=True)
        reviews = active_reviews(review_history)
        feedback = store.completed_feedback(job_id)
        headers = {"Content-Disposition": f'attachment; filename="tianluo-diagnosis-{job_id[:8]}.{format}"'}
        if format == "json":
            messages = trace["data"]["messages"]
            result = project_synthesis(job["result"], step_count=len(messages), outcome=trace["data"]["outcome"])
            status = job_review_status(job, reviews, messages=messages)
            payload = {"trace": trace_with_source_summary(trace, for_export=True),
                       "job": {**job, "result": public_report(result), "review_status": status},
                       "reviews": reviews, "feedback": feedback, "feedback_history": store.feedback_history(job_id)}
            if len(review_history) != len(reviews):
                payload["review_history"] = review_history
            return Response(json.dumps(payload, ensure_ascii=False, indent=2), media_type="application/json", headers=headers)
        if format != "md":
            raise HTTPException(422, "format 仅支持 json 或 md")
        return Response(markdown_report(trace, job, reviews, feedback), media_type="text/markdown", headers=headers)

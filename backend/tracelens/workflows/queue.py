import asyncio
from contextvars import copy_context
from time import monotonic
from tracelens.evaluation.demo import demo_report
from tracelens.diagnosis.modes import LEGACY_DEFAULT_MODE
from tracelens.diagnosis.orchestrator import diagnose_trace
from tracelens.diagnosis.engines.trace import ANALYSIS_KIND as PROCESS_QUALITY
from tracelens.diagnosis.inspection import inspect_trace
from tracelens.model_runtime.execution import active_execution, run_settings
from tracelens.model_runtime.errors import ModelError
from tracelens.observability import CURRENT, log_event, log_exception, log_scope
from tracelens.trajectories.models import Trajectory
from tracelens.storage.business_results import with_analysis_business
from tracelens.workflows.improvements.task import generate_agent_suggestions
from tracelens.workflows.discovery.scope import PROMPT_VERSION
from tracelens.workflows.discovery.task import DISCOVERY, discover_issues

class JobQueue:
    def __init__(self, store, settings):
        self.store, self.settings = store, settings
        self.tasks = {}
        self.active_slots = set()
        self.worker_limit = settings.concurrency
        self.started = False

    async def start(self):
        self.worker_context = copy_context()
        recovered = self.store.recover()
        log_event("queue.recovered", level="WARNING" if any(recovered.values()) else "INFO", **recovered)
        self.prune_superseded_runs()
        self.started = True
        await self.apply_settings()
        self.coordinator = asyncio.create_task(self.coordinate())

    async def coordinate(self):
        # Waiting for a child must never occupy a model worker (including concurrency=1).
        while self.started:
            try:
                await asyncio.to_thread(self.store.advance_full_analyses)
            except Exception as exc:
                log_exception('analysis.coordinator_failed', exc)
            await asyncio.sleep(0.6)

    async def stop(self):
        if self.started:
            self.coordinator.cancel()
            await asyncio.gather(self.coordinator, return_exceptions=True)
        self.started = False
        for task in self.tasks.values():
            task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        self.tasks.clear()

    async def apply_settings(self):
        """Apply the active diagnostic model's limit without interrupting running work."""
        execution, _ = active_execution(self.store, self.settings)
        previous = self.worker_limit
        self.worker_limit = execution.concurrency
        if not self.started:
            return
        self.tasks = {slot: task for slot, task in self.tasks.items() if not task.done()}
        for slot in range(self.worker_limit):
            if slot not in self.tasks:
                self.tasks[slot] = asyncio.create_task(self.worker(slot), context=self.worker_context.copy())
        if previous != self.worker_limit:
            log_event("queue.workers_changed", workers=self.worker_limit, active_jobs=len(self.active_slots))

    async def worker(self, slot):
        handlers = (("diagnosis", self.store.claim, self.diagnose_job),
                    ("task_improvement", self.store.claim_task_improvement, self.task_improvement),
                    ("inspection", self.store.claim_inspection, self.inspect_job))
        with log_scope(worker_slot=slot):
            try:
                while slot < self.worker_limit:
                    if len(self.active_slots) >= self.worker_limit:
                        await asyncio.sleep(0.3)
                        continue
                    for operation, claim, handle in handlers:
                        if item := claim():
                            self.active_slots.add(slot)
                            try:
                                await self.run_item(operation, handle, item)
                            finally:
                                self.active_slots.remove(slot)
                            break
                    else:
                        await asyncio.sleep(0.3)
            except Exception as exc:
                log_exception("queue.worker_failed", exc)
                raise

    async def run_item(self, operation, handle, item):
        if CURRENT.get() is None:
            await handle(item)
            return
        if operation == "task_improvement":
            ids = {"report_id": item["id"], "run_id": item["run_id"], "task_id": item["task_id"]}
        else:
            ids = {key: item.get(key) for key in ("task_id", "run_id", "trace_id")}
            ids.update(job_id=item["id"], attempt=item["attempts"] + 1)
        with log_scope(operation=operation, **ids):
            log_event("job.started")
            started = monotonic()
            try:
                status = await handle(item)
            except asyncio.CancelledError:
                log_event("job.interrupted", level="WARNING", duration_ms=round((monotonic() - started) * 1000, 2))
                raise
            else:
                log_event("job.finished", outcome=status, duration_ms=round((monotonic() - started) * 1000, 2))

    async def inspect_job(self, job):
        try:
            saved = self.store.trace(job['trace_id'], with_archive=True)
            # Do not mask a newer assessment by projecting the frozen outcome.
            data = saved['data']
            analysis = (data.get('outcome_deviation') or '').strip() or (data.get('business_analysis') or '').strip()
            if analysis:
                return self.store.finish_inspection(job, skipped_analysis=analysis)
            execution = run_settings(self.store, self.settings, job['config'])
            if not execution.ready:
                raise ModelError('原质检模型不可用，请检查系统设置。')
            trace = Trajectory.model_validate(with_analysis_business(saved, job)['data'])
            if trace.kind == 'demo' and not self.settings.enable_validation_data:
                raise ModelError('该历史轨迹不可执行质检。')
            with log_scope(connection_id=job['config'].get('model_connection_id'),
                           prompt_language=execution.prompt_language):
                extra = {'acceptance_standard': job['acceptance_standard']} if job.get('acceptance_standard') else {}
                report = await inspect_trace(trace, execution, **extra)
            return self.store.finish_inspection(job, result=report)
        except asyncio.CancelledError:
            self.store.finish_inspection(job, error='服务停止，质检已中断，可重试。')
            raise
        except Exception as exc:
            # Validation exceptions can contain trace data. Only expose sanitized provider errors.
            message = str(exc) if isinstance(exc, ModelError) else '结果质检失败，请检查服务日志后重试。'
            self.store.finish_inspection(job, error=message)
            log_exception('job.failed', exc, level='WARNING' if isinstance(exc, ModelError) else 'ERROR')
            return 'failed'

    async def diagnose_job(self, job):
        async def progress(stage, value, partial):
            self.store.update(job["id"], stage=stage, progress=value, result=partial)
        execution = self.settings
        try:
            saved = self.store.trace(job["trace_id"], with_archive=True)
            trace = Trajectory.model_validate(with_analysis_business(saved, job)["data"])
            if job["mode"] == "demo":
                if not self.settings.enable_validation_data:
                    raise ValueError("该历史诊断不可执行")
                if trace.kind != "demo":
                    raise ValueError("演示模式仅适用于内置合成样例")
                for stage, value in [("加载演示轨迹", 10), ("展示触发证据", 40), ("展示错误实例", 70), ("展示归因结果", 90)]:
                    await progress(stage, value, {})
                    await asyncio.sleep(0.25)
                report = demo_report()
            else:
                config = self.store.job_config(job['id']) or {}
                execution = run_settings(self.store, self.settings, config)
                mode = config.get("diagnosis_mode", LEGACY_DEFAULT_MODE)
                fresh = self.store.uses_fresh_diagnosis_cache(job['id'])
                with log_scope(connection_id=config.get("model_connection_id"), diagnosis_mode=mode,
                               prompt_language=execution.prompt_language):
                    log_event("job.input_ready", step_count=len(trace.messages), outcome=trace.outcome)
                    report = await diagnose_trace(trace, execution, progress, mode=mode, fresh_cache=fresh)
            stage = "过程评估完成" if report.get("analysis_kind") == PROCESS_QUALITY else "诊断完成"
            self.store.update(job["id"], status="completed", stage=stage, progress=100, result=report)
        except asyncio.CancelledError:
            self.store.update(job["id"], status="failed", stage="运行中断", error="服务停止，任务可重试")
            raise
        except Exception as exc:
            # Never persist provider payloads, authorization headers, or unknown exception text.
            message = str(exc) if isinstance(exc, (ModelError, ValueError)) else "诊断运行失败，请检查服务日志后重试"
            if execution.api_key:
                message = message.replace(execution.api_key, "[redacted]")
            fields = {}
            if isinstance(exc, ModelError) and exc.issues:
                partial = self.store.job(job['id']).get('result') or {}
                fields['result'] = {**partial, 'contract_issues': exc.issues,
                                    'usage': exc.usage or partial.get('usage'),
                                    'model_validation': exc.validation_events or partial.get('model_validation', [])}
            elif isinstance(exc, ModelError) and exc.usage:
                partial = self.store.job(job['id']).get('result') or {}
                fields['result'] = {**partial, 'usage': exc.usage}
            self.store.update(job["id"], status="failed", stage="诊断失败", error=message, **fields)
            log_exception("job.failed", exc, level="WARNING" if isinstance(exc, ModelError) else "ERROR")
            return "failed"
        else:
            self.prune_superseded_runs(job['id'])
            return "completed"

    def prune_superseded_runs(self, job_id=None):
        try:
            self.store.prune_superseded_runs(job_id)
        except Exception as exc:
            log_exception("storage.cleanup_failed", exc, level="WARNING")

    async def task_improvement(self, job):
        results = job['results']
        report_id = job['id']
        discovery = job['snapshot'].get('version') == DISCOVERY
        operation = '共性挖掘' if discovery else '改进建议生成'
        try:
            execution = run_settings(self.store, self.settings, job['config'])
            if not execution.ready:
                raise ModelError('本轮使用的模型连接不可用，请检查系统设置。')
            for agent in job['snapshot']['agents']:
                key = agent['key']
                prior = results.get(key, {})
                if prior.get('status') == 'completed':
                    continue
                try:
                    if discovery:
                        saved_requests = 0

                        def checkpoint(progress):
                            nonlocal saved_requests
                            current = progress['usage']['requests']
                            if current - saved_requests < 8:
                                return
                            saved_requests = current
                            progress['usage'] = {k: v + (prior.get('usage') or {}).get(k, 0)
                                                 for k, v in progress['usage'].items()}
                            results[key] = {**progress, 'retrying': True}
                            self.store.update_task_improvement(report_id, results)

                        result = await discover_issues(agent, execution, prior,
                                                       loader=self.store.discovery_input,
                                                       checkpoint=checkpoint)
                    else:
                        result = await generate_agent_suggestions(
                            agent, job['snapshot']['goal'], execution, prior=prior,
                            grouped=job['snapshot'].get('version') == PROMPT_VERSION,
                        )
                except ModelError as exc:
                    result = {**(prior if discovery else {}), 'status': 'failed', 'error': str(exc), 'usage': exc.usage}
                    log_exception("improvement.group_failed", exc, level="WARNING")
                # A failed retry must not erase previously validated suggestions.
                usage = {field: (prior.get('usage') or {}).get(field, 0) + (result.get('usage') or {}).get(field, 0)
                         for field in ('requests', 'prompt_tokens', 'completion_tokens')}
                if prior.get('status') == 'partial' and result['status'] == 'failed':
                    result = ({**result, 'status': 'partial'} if discovery else {**prior, 'error': result['error']})
                result.pop('retrying', None)
                results[key] = {**result, 'usage': usage}
                self.store.update_task_improvement(report_id, results)
            completed = sum(result['status'] == 'completed' for result in results.values())
            partial = sum(result['status'] == 'partial' for result in results.values())
            status = 'completed' if completed == len(results) else 'partial' if completed or partial else 'failed'
            self.store.update_task_improvement(report_id, results, status=status)
            log_event("improvement.groups_finished",
                      completed_count=completed, partial_count=partial,
                      failed_count=sum(result['status'] == 'failed' for result in results.values()))
            return status
        except asyncio.CancelledError:
            self.store.update_task_improvement(report_id, results, status='failed', error=f'服务停止，{operation}已中断，可重试。')
            raise
        except Exception as exc:
            message = str(exc) if isinstance(exc, ModelError) else f'{operation}失败，请检查服务日志后重试。'
            self.store.update_task_improvement(report_id, results, status='failed', error=message)
            log_exception("job.failed", exc, level="WARNING" if isinstance(exc, ModelError) else "ERROR")
            return "failed"

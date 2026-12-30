import asyncio
from contextvars import copy_context
from time import monotonic

from filelock import FileLock, Timeout

from tracelens.model_runtime import activity
from tracelens.storage.cancellation import cancelled_items
from tracelens.storage.recovery import busy, fail_running
from tracelens.workflows.queue_io import storage_call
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
        self.in_flight = {}
        self.pending_failures = {}
        self.worker_limit = settings.concurrency
        self.started = False
        self.owner = FileLock(settings.data_dir / ".job-queue.lock", timeout=0)

    async def start(self):
        self.worker_context = copy_context()
        self.wakeup = asyncio.Event()
        self.started = True
        self.coordinator = None
        await self.take_ownership()
        self.coordinator = asyncio.create_task(self.coordinate())

    async def take_ownership(self):
        # Multiple app instances may serve the same workspace during a restart.
        # Only one may recover abandoned work or issue new model requests.
        try:
            self.owner.acquire()
        except Timeout:
            return
        try:
            recovered = await storage_call(self.store.recover, resume=True)
            log_event("queue.recovered", level="WARNING" if any(recovered.values()) else "INFO", **recovered)
            await storage_call(self.prune_superseded_runs)
            await self.apply_settings()
        except BaseException:
            self.owner.release()
            raise

    async def coordinate(self):
        # Waiting for a child must never occupy a model worker (including concurrency=1).
        while self.started:
            try:
                if not self.owner.is_locked:
                    await self.take_ownership()
                elif any(task.done() for task in self.tasks.values()):
                    await self.apply_settings()
                if self.owner.is_locked:
                    await self.interrupt_cancelled()
                    await self.flush_failures()
                    await storage_call(self.store.advance_full_analyses)
            except Exception as exc:
                log_exception('analysis.coordinator_failed', exc)
            try:
                await asyncio.wait_for(self.wakeup.wait(), timeout=0.6)
            except TimeoutError:
                pass
            self.wakeup.clear()

    def wake(self):
        if self.started:
            self.wakeup.set()

    async def interrupt_cancelled(self):
        # Snapshot task identities before yielding. Never cancel a replacement worker.
        active = self.in_flight.copy()
        if active:
            for key in await storage_call(cancelled_items, self.store, tuple(active)):
                item = active[key]
                if not item.done() and not item.cancelling():
                    item.cancel()

    async def stop(self):
        self.started = False
        if getattr(self, "coordinator", None):
            self.coordinator.cancel()
            await asyncio.gather(self.coordinator, return_exceptions=True)
        for task in self.tasks.values():
            task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        self.tasks.clear()
        self.pending_failures.clear()
        self.owner.release()

    async def apply_settings(self):
        """Apply the active diagnostic model's limit without interrupting running work."""
        execution, _ = active_execution(self.store, self.settings)
        previous = self.worker_limit
        self.worker_limit = execution.concurrency
        if not self.started or not self.owner.is_locked:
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
        cursor = 0
        with log_scope(worker_slot=slot):
            while self.started and slot < self.worker_limit:
                if len(self.active_slots) >= self.worker_limit:
                    await asyncio.sleep(0.3)
                    continue
                self.active_slots.add(slot)
                item = None
                try:
                    for offset in range(len(handlers)):
                        index = (cursor + offset) % len(handlers)
                        operation, claim, handle = handlers[index]
                        try:
                            item = await storage_call(claim)
                        except Exception as exc:
                            log_exception("queue.claim_failed", exc, operation=operation)
                            continue
                        if item:
                            cursor = (index + 1) % len(handlers)
                            await self.execute(operation, handle, item)
                            break
                finally:
                    self.active_slots.remove(slot)
                if not item:
                    await asyncio.sleep(0.3)

    async def execute(self, operation, handle, item):
        key = (operation, item["id"])
        try:
            async with activity.watch_job(self.settings.data_dir):
                # Stop only this item. The slot remains available for other tasks.
                running = asyncio.create_task(self.run_item(operation, handle, item))
                self.in_flight[key] = running
                try:
                    await running
                finally:
                    self.in_flight.pop(key, None)
            return
        except asyncio.CancelledError:
            # Leave interrupted rows recoverable until the next owner takes over.
            if not self.started:
                raise
            if await storage_call(cancelled_items, self.store, [key]):
                return
            message = "执行意外中断，请重试。"
        except TimeoutError as exc:
            log_exception("queue.job_stalled", exc, operation=operation, job_id=item["id"])
            message = "任务长时间无进展，已停止本次执行。请检查模型服务后重试。"
        except Exception as exc:
            log_exception("queue.item_failed", exc, operation=operation, job_id=item["id"])
            message = "任务执行或保存异常，请查看服务日志后重试。"
        await self.record_failure(operation, item, message)

    async def record_failure(self, operation, item, message):
        try:
            await storage_call(fail_running, self.store, operation, item, message)
        except Exception as exc:
            # DB outage or disk full. Only retain the row identity, never the trace.
            ref = {key: item[key] for key in ("id", "attempts") if key in item}
            self.pending_failures[operation, item["id"]] = monotonic() + 10, ref, message
            log_exception("queue.failure_write_failed", exc, operation=operation, job_id=item["id"])
        else:
            self.pending_failures.pop((operation, item["id"]), None)

    async def flush_failures(self):
        for (operation, _), (due, ref, message) in list(self.pending_failures.items()):
            if monotonic() >= due:
                await self.record_failure(operation, ref, message)

    async def run_item(self, operation, handle, item):
        # A stop can commit between the worker claim and registration in in_flight.
        if await storage_call(cancelled_items, self.store, [(operation, item["id"])]):
            return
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
            saved = await storage_call(self.store.trace, job['trace_id'], with_archive=True)
            # Do not mask a newer assessment by projecting the frozen outcome.
            data = saved['data']
            analysis = (data.get('outcome_deviation') or '').strip() or (data.get('business_analysis') or '').strip()
            if analysis:
                return await storage_call(self.store.finish_inspection, job, skipped_analysis=analysis)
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
            return await storage_call(self.store.finish_inspection, job, result=report)
        except Exception as exc:
            # Validation exceptions can contain trace data. Only expose sanitized provider errors.
            message = str(exc) if isinstance(exc, ModelError) else '结果质检失败，请检查服务日志后重试。'
            await storage_call(self.store.finish_inspection, job, error=message)
            log_exception('job.failed', exc, level='WARNING' if isinstance(exc, ModelError) else 'ERROR')
            return 'failed'

    async def diagnose_job(self, job):
        progress_lock = asyncio.Lock()

        async def progress(stage, value, partial):
            activity.progress()
            async with progress_lock:
                try:
                    if not await storage_call(self.store.update, job["id"], stage=stage, progress=value, result=partial):
                        raise asyncio.CancelledError
                except Exception as exc:
                    if not busy(exc):
                        raise
                    log_exception("queue.progress_delayed", exc, level="WARNING")
        execution = self.settings
        try:
            saved = await storage_call(self.store.trace, job["trace_id"], with_archive=True)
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
                with log_scope(connection_id=config.get("model_connection_id"), diagnosis_mode=mode,
                               prompt_language=execution.prompt_language):
                    log_event("job.input_ready", step_count=len(trace.messages), outcome=trace.outcome)
                    report = await diagnose_trace(trace, execution, progress, mode=mode)
            stage = "过程评估完成" if report.get("analysis_kind") == PROCESS_QUALITY else "诊断完成"
            if not await storage_call(self.store.update, job["id"], status="completed", stage=stage,
                                      progress=100, result=report):
                return "cancelled"
        except Exception as exc:
            # Never persist provider payloads, authorization headers, or unknown exception text.
            message = str(exc) if isinstance(exc, ModelError) else "诊断运行失败，请检查服务日志后重试"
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
            await storage_call(self.store.update, job["id"], status="failed", stage="诊断失败", error=message, **fields)
            log_exception("job.failed", exc, level="WARNING" if isinstance(exc, ModelError) else "ERROR")
            return "failed"
        else:
            await storage_call(self.prune_superseded_runs, job['id'])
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
                    prior.pop('retrying', None)
                    continue
                saved_requests, saved_at = 0, monotonic()

                def cumulative(usage):
                    return {field: (prior.get('usage') or {}).get(field, 0) + (usage or {}).get(field, 0)
                            for field in ('requests', 'prompt_tokens', 'completion_tokens')}

                async def checkpoint(progress, *, force=False):
                    nonlocal saved_requests, saved_at
                    activity.progress()
                    current = progress['usage']['requests']
                    if discovery and not force and current - saved_requests < 8 and monotonic() - saved_at < 60:
                        return
                    results[key] = {'status': 'pending', **progress, 'retrying': True,
                                    'usage': cumulative(progress['usage'])}
                    if not await storage_call(self.store.update_task_improvement, report_id, results):
                        raise asyncio.CancelledError
                    saved_requests, saved_at = current, monotonic()

                try:
                    if discovery:
                        result = await discover_issues(agent, execution, prior,
                                                       loader=self.store.discovery_input, checkpoint=checkpoint)
                    else:
                        result = await generate_agent_suggestions(
                            agent, job['snapshot']['goal'], execution, prior=prior, checkpoint=checkpoint,
                            grouped=job['snapshot'].get('version') == PROMPT_VERSION,
                        )
                except Exception as exc:
                    # Retain the latest validated checkpoint, even if the serializer
                    # or a later group failed. Never expose arbitrary exception text.
                    saved = results.get(key, prior)
                    message = str(exc) if isinstance(exc, ModelError) else f'{operation}异常，请检查服务日志后重试。'
                    result = {**saved, 'status': 'partial' if saved.get('status') == 'partial' else 'failed',
                              'error': message}
                    if isinstance(exc, ModelError) and exc.usage:
                        result['usage'] = cumulative(exc.usage)
                    log_exception("improvement.group_failed", exc,
                                  level="WARNING" if isinstance(exc, ModelError) else "ERROR")
                else:
                    result = {**result, 'usage': cumulative(result.get('usage'))}
                    if prior.get('status') == 'partial' and result['status'] == 'failed':
                        result = {**result, 'status': 'partial'}
                result.pop('retrying', None)
                results[key] = result
                if not await storage_call(self.store.update_task_improvement, report_id, results):
                    return 'cancelled'
            completed = sum(result['status'] == 'completed' for result in results.values())
            partial = sum(result['status'] == 'partial' for result in results.values())
            status = 'completed' if completed == len(results) else 'partial' if completed or partial else 'failed'
            if not await storage_call(self.store.update_task_improvement, report_id, results, status=status):
                return 'cancelled'
            log_event("improvement.groups_finished",
                      completed_count=completed, partial_count=partial,
                      failed_count=sum(result['status'] == 'failed' for result in results.values()))
            return status
        except Exception as exc:
            message = str(exc) if isinstance(exc, ModelError) else f'{operation}失败，请检查服务日志后重试。'
            await storage_call(self.store.update_task_improvement, report_id, results, status='failed', error=message)
            log_exception("job.failed", exc, level="WARNING" if isinstance(exc, ModelError) else "ERROR")
            return "failed"

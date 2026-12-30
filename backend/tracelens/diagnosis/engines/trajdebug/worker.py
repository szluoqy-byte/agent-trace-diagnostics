"""Run unmodified upstream stages; capture transport usage and stage artifacts."""
import asyncio
import contextlib
import json
import os
from pathlib import Path
import sys
import threading
import time

from openai import APIError, APIStatusError

from tracelens.model_runtime.errors import LENGTH_REASONS
from tracelens.diagnosis.engines.trajdebug.report import STAGES, VENDOR, verify_upstream
from tracelens.diagnosis.engines.trajdebug.transport import configure_model
from tracelens.model_runtime.headers import parse_headers
from tracelens.model_runtime.concurrency import ModelSlots, WORKSPACE_ENV
from tracelens.diagnosis.acceptance import acceptance_context, attach_acceptance_context
from tracelens.model_runtime.prompt_language import localize_model
from tracelens.model_runtime.request_log import model_call
from tracelens.observability import log_event, log_exception, worker_logging


class Usage:
    def __init__(self):
        self.lock = threading.Lock()
        self.transport_failure = None
        self.data = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0,
                     "cache_hits": 0, "failed_requests": 0, "empty_responses": 0}

    def add(self, **values):
        with self.lock:
            for key, value in values.items():
                self.data[key] += value

    def snapshot(self):
        with self.lock:
            return dict(self.data)

    def attach(self, model, config, *, operation="trajdebug", stage=None):
        model.client = model.client.with_options(timeout=config["timeout"], max_retries=0)
        configure_model(model, stream=config.get("stream", False), request_parameters=config.get("request_parameters"),
                        headers=parse_headers(os.environ.get("TRACELENS_MODEL_HEADERS")))
        # Response hooks fire before httpx reads the body. Count usage after SSE assembly.
        send = model.http_client.send

        def count_attempt(request, **kwargs):
            self.add(requests=1)
            try:
                reply = send(request, **kwargs)
            except Exception:
                self.add(failed_requests=1)
                raise
            if reply.status_code >= 400:
                self.add(failed_requests=1)
                return reply
            try:
                usage = reply.json().get("usage") or {}
                self.add(prompt_tokens=int(usage.get("prompt_tokens") or 0), completion_tokens=int(usage.get("completion_tokens") or 0),
                         reasoning_tokens=int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or usage.get("reasoning_tokens") or 0))
            except (ValueError, TypeError, AttributeError):
                pass
            return reply

        model.http_client.send = count_attempt
        if slots := ModelSlots.from_environment():
            slots.attach(model.http_client, operation=operation, model=config["model"], stage=stage,
                         max_retries=config["max_retries"])
        # The pinned generator catches all exceptions in a three-pass parse
        # loop. Do not let it multiply exhausted HTTP retries or accept a prefix.
        create = model._create_completion

        def guarded(messages, max_tokens, temperature, response_format):
            if self.transport_failure:
                raise RuntimeError("Model transport failed")
            try:
                completion = create(messages, min(max_tokens, config["max_tokens"]), temperature, response_format)
            except APIError as exc:
                self.transport_failure = exc.status_code if isinstance(exc, APIStatusError) else "connection"
                raise
            choice = completion.choices[0] if completion.choices else None
            if (not choice or choice.finish_reason in LENGTH_REASONS or choice.finish_reason == "content_filter"
                    or getattr(choice.message, "refusal", None) or not (choice.message.content or "").strip()):
                raise RuntimeError("Incomplete model result")
            return completion

        model._create_completion = guarded
        for name in ("generate", "generate_chat"):
            def wrap(*args, _call=getattr(model, name), **kwargs):
                with model_call():
                    result = _call(*args, **kwargs)
                return_usage = kwargs.get("return_usage", args[4] if len(args) > 4 else False)
                text = result[0] if return_usage else result
                if not text:
                    self.add(empty_responses=1)
                return result
            setattr(model, name, wrap)


class _NoCache:
    """The pinned APIModel requires a cache object even for fresh inference."""
    add_n = 0

    def __init__(self, path):
        pass

    def check_prompt(self, prompt):
        return None

    def save_prompt(self, prompt, response):
        pass

    def maybe_flush(self, threshold=None):
        pass

    def flush(self):
        pass

    def close(self):
        pass


async def run(directory):
    verify_upstream()
    sys.path.insert(0, str(VENDOR / "detector"))
    # This adapter only lives in our isolated worker. Never open legacy pickle files.
    from utils import model as upstream_model
    upstream_model.Cache = _NoCache
    from stage_a_diagnosis import StageACompressor
    from stage_b_per_step import StageBDetector
    from stage_c_phase1_cluster import Phase1Clusterer
    from stage_c_phase2_state import Phase2Annotator
    from stage_c_phase3_assemble import Phase3Assembler
    config = json.loads((directory / "settings.json").read_text(encoding="utf-8"))
    acceptance = acceptance_context(config.get("outcome_deviation"), config.get("prompt_language", "en"))
    usage = Usage()
    metrics, outputs = [], {}
    stream = sys.stdout
    def event(name, percent):
        payload = {"stage": name, "progress": percent, "usage": usage.snapshot(), "stage_metrics": metrics}
        if isinstance(usage.transport_failure, int):
            payload["http_status"] = usage.transport_failure
        stream.write("TRACELENS_EVENT " + json.dumps(payload, ensure_ascii=False) + "\n")
        stream.flush()
    classes = [StageACompressor, StageBDetector, Phase1Clusterer, Phase2Annotator, Phase3Assembler]
    input_file = str(directory / "input.json")
    paths = {"stage_a": directory / "input_stage_a.json", "stage_b": directory / "input_stage_b.json",
             "phase1": directory / "input_stage_c_phase1.json", "phase2": directory / "input_stage_c_phase2.json",
             "final": directory / "input_final.json"}
    current_progress = 0
    key = None
    try:
        for (key, name, start, end), cls in zip(STAGES, classes):
            current_progress = start
            log_event("engine.stage_started", stage=key)
            event(name, start)
            stage_config = {"base_url": config["base_url"], "model": config["model"], "api_key": os.environ["OPENAI_API_KEY"],
                            "cache_url": "disabled", "max_tokens": config["max_tokens"],
                            "llm_concurrency": config["llm_concurrency"], "llm_timeout_seconds": config["timeout"]}
            if os.getenv(WORKSPACE_ENV):
                # Upstream wall-clock timers include time spent waiting for an
                # admission slot or RPM reset. Attach the timeout to HTTP I/O instead.
                stage_config.update(request_timeout=float("inf"), llm_call_timeout=float("inf"),
                                    llm_timeout_seconds=float("inf"))
            if key == "phase1":
                # Upstream exposes this switch. Its clustering prompt has no
                # 'json' keyword, which some compatible JSON-mode APIs require.
                stage_config["judgement_force_json"] = config.get("cluster_json_mode", False)
            before, started = usage.snapshot(), time.monotonic()
            with contextlib.redirect_stdout(sys.stderr):
                stage = cls(stage_config)
                model = getattr(stage, "compress_model", None) or stage.model
                localize_model(model, config.get("prompt_language", "en"))
                if acceptance and key in {"stage_b", "final"}:
                    attach_acceptance_context(model, acceptance)
                usage.attach(model, config, stage=key)
                try:
                    if key == "stage_a":
                        payload = await stage.process_file(input_file, str(directory))
                    elif key == "stage_b":
                        payload = await stage.process_file(str(paths["stage_a"]), input_file, str(directory))
                    elif key == "phase1":
                        payload = await stage.process_file(str(paths["stage_b"]), str(directory))
                    elif key == "phase2":
                        payload = await stage.process_file(str(paths["phase1"]), input_file, str(directory))
                    else:
                        payload = await stage.assemble_file(str(paths["phase2"]), str(directory), trajectory_file=input_file)
                finally:
                    stage.close()
            if payload is None:
                raise RuntimeError("Upstream stage returned no output")
            after = usage.snapshot()
            delta = {k: after[k] - before[k] for k in after}
            metrics.append({"id": key, "name": name, "seconds": round(time.monotonic() - started, 2), **delta})
            outputs[key] = payload
            if usage.transport_failure or delta["empty_responses"]:
                raise RuntimeError("Incomplete upstream stage")
            log_event("engine.stage_finished", stage=key, duration_ms=round((time.monotonic() - started) * 1000, 2),
                      request_count=delta["requests"], input_tokens=delta["prompt_tokens"],
                      output_tokens=delta["completion_tokens"], cached_count=delta["cache_hits"])
            event(name, end)
        (directory / "result.json").write_text(json.dumps({"outputs": outputs, "usage": usage.snapshot(), "stage_metrics": metrics}, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        log_exception("engine.stage_failed", exc, stage=key)
        event("诊断失败", current_progress)
        (directory / "failure.json").write_text(json.dumps({"failure_type": type(exc).__name__, "completed_stages": list(outputs), "usage": usage.snapshot(), "stage_metrics": metrics}), encoding="utf-8")
        return 1
    return 0


if __name__ == "__main__":
    with worker_logging():
        raise SystemExit(asyncio.run(run(Path(sys.argv[1]))))

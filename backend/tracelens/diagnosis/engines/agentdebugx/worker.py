"""Run the official AgentDebugX read-only text diagnosis in an isolated process."""

import contextlib
from dataclasses import asdict
import json
import os
import sys

import httpx

from tracelens.diagnosis.acceptance import acceptance_context
from tracelens.model_runtime.headers import merge_headers, parse_headers
from tracelens.model_runtime.errors import LENGTH_REASONS
from tracelens.model_runtime.http import model_http_client
from tracelens.model_runtime.concurrency import ModelSlots
from tracelens.model_runtime.request_log import model_attempt, model_call
from tracelens.model_runtime.request_parameters import chat_parameters
from tracelens.model_runtime.streaming import attach_streaming
from tracelens.model_runtime.prompt_language import normalize_prompt_language
from tracelens.observability import log_event, log_scope, worker_logging
from tracelens.diagnosis.engines.agentdebugx.prompts import render_diagnostic_prompt
from tracelens.diagnosis.engines.agentdebugx.source import load_vendored_agentdebugx

load_vendored_agentdebugx()

from agentdebug.diagnose.detect.analyzers import HeuristicAnalyzer
from agentdebug.diagnose.profiles.deepdebug import DeepDebugAnalyzer
from agentdebug.diagnose.recover import DeepDebugRecovery
from agentdebug.runtime import OpenAICompatClient, extract_json_block
from agentdebug.runtime import llm as upstream_llm
from agentdebug.schema import AgentTrajectory, DiagnosticReport, FailureFinding, FailureMode


class InstrumentedHTTPX:
    """Gate each POST in the vendored client's retry loop."""

    def __init__(self, slots, max_retries):
        self.max_retries = max_retries
        self.slots = slots

    def __getattr__(self, name):
        return getattr(httpx, name)

    def post(self, url, *, headers, json, timeout):
        with model_http_client(timeout=timeout) as client:
            if json.get("stream"):
                attach_streaming(client)
            if self.slots:
                self.slots.attach(client, operation="agentdebugx", model=json.get("model"),
                                  max_retries=self.max_retries)
                return client.post(url, headers=headers, json=json)
            request = client.build_request("POST", url, headers=headers, json=json)
            with model_attempt(request, operation="agentdebugx", model=json.get("model")) as complete:
                response = client.send(request)
                complete(response)
                return response


class WorkbenchModel(OpenAICompatClient):
    """Apply connection settings and language at the upstream client boundary."""

    def __init__(self, settings, *, outcome_deviation=""):
        base_url = settings["base_url"].strip().rstrip("/").removesuffix("/chat/completions").rstrip("/")
        super().__init__(
            base_url=base_url, api_key=os.environ["OPENAI_API_KEY"], model=settings["model"],
            timeout=settings["timeout"], max_retries=0,
            default_max_tokens=min(8192, settings["max_tokens"]),
        )
        self.configured_headers = parse_headers(os.environ.get("TRACELENS_MODEL_HEADERS"))
        self.request_parameters = settings.get("request_parameters", {})
        self.stream = settings.get("stream", False)
        self.language = normalize_prompt_language(settings["prompt_language"])
        self.acceptance = acceptance_context(outcome_deviation, self.language)
        self.max_tokens = settings["max_tokens"]
        self.blocked = False
        self.calls = 0
        self.valid_responses = 0
        self.failure = {"kind": "response"}
        self.stage = "deepdebug"

    def complete(self, messages, *, max_tokens=None, timeout=None, **kwargs):
        if self.blocked:
            raise RuntimeError("Model requests unavailable for this run")
        self.calls += 1
        try:
            with model_call(), log_scope(stage=self.stage):
                result = super().complete(
                    messages,
                    max_tokens=min(max_tokens or self.default_max_tokens, self.max_tokens),
                    timeout=min(timeout or self.timeout, self.timeout), **kwargs,
                )
            choice = (result.raw.get("choices") or [{}])[0]
            reason = choice.get("finish_reason")
            if reason in LENGTH_REASONS or reason == "content_filter" or choice.get("message", {}).get("refusal"):
                self.failure = {"kind": "length" if reason in LENGTH_REASONS else "response"}
                raise RuntimeError("Incomplete model result")
            if extract_json_block(result.text) is not None:
                self.valid_responses += 1
            else:
                self.failure = {"kind": "response"}
                log_event("model.response_rejected", level="WARNING", operation="agentdebugx",
                          stage=self.stage, error_code=self.failure["kind"])
        except httpx.HTTPStatusError as exc:
            self.blocked = exc.response.status_code in (401, 402, 403, 404, 429)
            self.failure = {"kind": "http", "status": exc.response.status_code}
            raise
        except httpx.TimeoutException:
            self.failure = {"kind": "timeout"}
            raise
        except httpx.RequestError:
            self.failure = {"kind": "connection"}
            raise
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            self.failure = {"kind": "response"}
            raise
        return result

    def format_diagnostic_prompt(self, key, default, values):
        self.stage = key
        prompt = render_diagnostic_prompt(self.language, key, default, values)
        return prompt + self.acceptance if key == "refine.prior_signals" else prompt

    def _post(self, url, headers, body, timeout):
        headers = merge_headers(headers, self.configured_headers, stream=self.stream)
        request = chat_parameters({**body, **self.request_parameters}, stream=self.stream)
        return super()._post(url, headers, request, timeout)


def run(payload):
    trajectory = AgentTrajectory.model_validate(payload["trajectory"])
    model = WorkbenchModel(payload["settings"], outcome_deviation=payload.get("outcome_deviation", ""))
    detection = HeuristicAnalyzer().analyze(trajectory)
    links = []
    if payload["outcome"] == "succeeded":
        summary = "业务运行成功，无需失败归因。" if model.language == "zh" else "The run succeeded. No failure attribution is needed."
        report = DiagnosticReport(trace_id=trajectory.trace_id, task_id=trajectory.task_id, summary=summary,
                                  metadata={"task_success": True})
    else:
        prior_findings = detection.findings
        if model.acceptance:
            # A step-less lead enables the native prior-signals hook. The full
            # observation is rendered separately from the 200-character evidence field.
            acceptance_lead = FailureFinding(failure_mode=FailureMode(
                mode_id="post_run_acceptance", name="Post-run acceptance",
                family="external_context", description="Business deviation reported after execution.",
            ))
            prior_findings = [acceptance_lead, *prior_findings]
        analysis = DeepDebugAnalyzer(llm=model, prior_findings=prior_findings).analyze(trajectory)
        if not model.valid_responses:
            # Upstream may catch model exceptions and fall back to heuristics.
            return {"failure": model.failure}
        report = analysis.report
        if analysis.diagnosis:
            links = [asdict(ref) for ref in analysis.diagnosis.evidence_references]
        proposals = DeepDebugRecovery().suggest(trajectory, report)
        values = [asdict(proposal) for proposal in proposals]
        report.recovery = {"method": "deepdebug", "proposal_count": len(values), "proposals": values,
                           "primary": values[0] if values else None}
    return {"diagnosis": report.model_dump(mode="json"), "detection": detection.model_dump(mode="json"),
            "evidence": links, "usage": {"requests": model.calls, "request_unit": "completion_calls",
                                       "prompt_tokens": model.usage_total.prompt_tokens,
                                       "completion_tokens": model.usage_total.completion_tokens}}


if __name__ == "__main__":
    with worker_logging(), log_scope(engine="agentdebugx"):
        payload = json.load(sys.stdin)
        upstream_llm.httpx = InstrumentedHTTPX(ModelSlots.from_environment(), payload["settings"]["max_retries"])
        with contextlib.redirect_stdout(sys.stderr):
            result = run(payload)
        print(json.dumps(result, ensure_ascii=False))

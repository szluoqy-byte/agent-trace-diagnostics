"""Structured operational metadata shared by the API and diagnostic workers."""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys

from filelock import FileLock, Timeout


LOG_NAME = "service.jsonl"
CHILD_CONFIG = "TRACELENS_WORKER_LOG_CONFIG"
LEVELS = {"DEBUG": logging.DEBUG, "INFO": logging.INFO, "WARNING": logging.WARNING, "ERROR": logging.ERROR}
CURRENT = ContextVar("operational_log", default=None)
FIELDS = ContextVar("operational_log_fields", default={})
# Operational fields only. Call sites supply IDs, enums, counts, or timings.
LABELS = {
    "request_id", "job_id", "previous_job_id", "task_id", "run_id", "trace_id", "feedback_id", "report_id",
    "engine_run_id", "operation", "engine", "stage", "outcome", "error_code", "error_type",
    "cache_status", "connection_id", "model", "prompt_language", "diagnosis_mode", "strategy", "explanation_status",
    "route", "method", "model_call_id", "model_request_id", "provider_request_id", "finish_reason", "response_type",
}
NUMBERS = {
    "http_status", "duration_ms", "queue_wait_ms", "request_bytes", "response_bytes",
    "retry_after_seconds", "rate_limit_retry", "repair_part",
    "worker_pid", "worker_slot", "exit_code", "attempt", "retry_index", "active_jobs",
    "input_tokens", "output_tokens", "output_limit", "total_tokens", "reasoning_tokens", "cached_input_tokens",
    "request_count", "step_count", "file_count", "trace_count", "invalid_file_count",
    "engine_count", "completed_count", "partial_count", "failed_count", "expected_count", "invalid_count", "cached_count", "recovered_jobs",
    "recovered_feedback", "recovered_improvements", "recovered_inspections", "workers",
}
IDENTIFIERS = {name for name in LABELS if name.endswith("_id")} - {"provider_request_id"}
SAFE_LABEL = re.compile(r"[A-Za-z0-9._:/{}-]{1,160}\Z")
SAFE_PROVIDER_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
SECRET_LIKE = re.compile(r"(?i)^(?:sk[-_]|bearer|eyJ|gh[pousr]_|github_pat_|xox[baprs]-|AKIA[A-Z0-9])")


def safe_provider_id(value, excluded=()):
    if (isinstance(value, str) and SAFE_PROVIDER_ID.fullmatch(value)
            and not SECRET_LIKE.match(value) and all(value not in item for item in excluded if item)):
        return value
    return None


def log_fields(fields):
    selected = {}
    for key, value in fields.items():
        if key in NUMBERS and type(value) in (int, float):
            selected[key] = value
        elif key in LABELS and isinstance(value, str) and SAFE_LABEL.fullmatch(value):
            if key in IDENTIFIERS and not re.fullmatch(r"[a-f0-9]{32}|environment", value):
                continue
            if key in {"provider_request_id", "model"} and SECRET_LIKE.match(value):
                continue
            selected[key] = value
    return selected


def integer_env(name, default, minimum, maximum):
    try:
        return max(minimum, min(maximum, int(os.environ.get(name, default))))
    except ValueError:
        return default


class LockedLogFile(RotatingFileHandler):
    """Release file handles between writes so rotation works across workers on Windows."""

    def __init__(self, path, max_bytes, backups, *, console):
        super().__init__(path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8", delay=True)
        self.file_lock = FileLock(str(path) + ".lock", timeout=0.5)
        self.console = console
        self.reported_failure = False

    def _open(self):
        return open(self.baseFilename, self.mode, encoding=self.encoding,
                    opener=lambda path, flags: os.open(path, flags, 0o600))

    def emit(self, record):
        try:
            with self.file_lock:
                try:
                    super().emit(record)
                finally:
                    if self.stream:
                        self.stream.close()
                        self.stream = None
        except (OSError, Timeout):
            self.handleError(record)

    def handleError(self, record):
        if not self.reported_failure:
            self.reported_failure = True
            print('{"event":"logging.file_unavailable","level":"WARNING"}', file=sys.stderr)
        if not self.console:
            print(record.msg, file=sys.stderr)


class ServiceLog:
    def __init__(self, directory, level, max_bytes, backups, console):
        self.directory = Path(directory)
        self.level = LEVELS.get(level, logging.INFO)
        self.config = {"directory": str(self.directory), "level": level, "max_bytes": max_bytes,
                       "backups": backups, "console": console}
        self.file = LockedLogFile(self.directory / LOG_NAME, max_bytes, backups, console=console)
        self.console = console
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError:
            # File-handler fallback retains events on stderr if deployment storage is unavailable.
            pass

    @classmethod
    def from_environment(cls, data_dir):
        directory = Path(os.environ.get("TRACELENS_LOG_DIR") or (Path(data_dir) / "logs")).resolve()
        return cls(directory, os.getenv("TRACELENS_LOG_LEVEL", "INFO").upper(),
                   integer_env("TRACELENS_LOG_MAX_BYTES", 10 * 1024**2, 1024, 1024**3),
                   integer_env("TRACELENS_LOG_BACKUPS", 5, 1, 100),
                   os.getenv("TRACELENS_LOG_CONSOLE", "0").lower() in {"1", "true", "yes"})

    def write(self, event, level, fields, exception=None):
        if LEVELS[level] < self.level:
            return
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": level, "event": event, "pid": os.getpid(), **log_fields(fields),
        }
        if exception:
            record["exception"] = exception
        text = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        self.file.handle(logging.LogRecord("tracelens", LEVELS[level], "", 0, text, (), None))
        if self.console:
            print(text, file=sys.stderr)


@contextmanager
def log_scope(*, service=None, **fields):
    sink_token = CURRENT.set(service) if service is not None else None
    context_token = FIELDS.set({**FIELDS.get(), **log_fields(fields)})
    try:
        yield
    finally:
        FIELDS.reset(context_token)
        if sink_token is not None:
            CURRENT.reset(sink_token)


def log_event(event, *, level="INFO", **fields):
    if sink := CURRENT.get():
        sink.write(event, level, {**FIELDS.get(), **fields})


def log_exception(event, exc, *, level="ERROR", **fields):
    if not (sink := CURRENT.get()):
        return
    # Stack locations are sufficient to find the failing call site. Exception
    # messages, code lines and locals can contain credentials and captured data.
    exceptions = []
    while exc is not None and len(exceptions) < 3:
        frames = []
        frame = exc.__traceback__
        while frame is not None:
            code = frame.tb_frame.f_code
            file = code.co_filename.replace("\\", "/")
            if "/tracelens/" in file:
                frames.append({"file": file.rsplit("/tracelens/", 1)[1], "line": frame.tb_lineno,
                               "function": code.co_name})
            frame = frame.tb_next
        exceptions.append({"type": type(exc).__name__, "frames": frames[-10:]})
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    sink.write(event, level, {**FIELDS.get(), "error_type": exceptions[0]["type"], **fields}, exceptions)


def worker_log_environment():
    sink = CURRENT.get()
    # An empty value prevents inheriting a launcher context from another process.
    return {CHILD_CONFIG: json.dumps({"log": sink.config, "fields": FIELDS.get()}) if sink else ""}


@contextmanager
def worker_logging():
    raw = os.environ.get(CHILD_CONFIG)
    config = json.loads(raw) if raw else {}
    service = ServiceLog(**config["log"]) if config else None
    with log_scope(service=service, **config.get("fields", {})):
        try:
            yield
        except Exception as exc:
            log_exception("worker.crashed", exc)
            raise

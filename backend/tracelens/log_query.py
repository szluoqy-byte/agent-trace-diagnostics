"""Query structured service logs on the deployment host."""

import argparse
from collections import deque
import json
from pathlib import Path
import os
import sys

from tracelens.config import Settings
from tracelens.observability import LEVELS, LOG_NAME


FILTERS = ("request_id", "task_id", "run_id", "job_id", "trace_id", "engine_run_id", "feedback_id",
           "report_id", "model_call_id", "model_request_id", "provider_request_id", "connection_id",
           "engine", "operation", "stage", "event", "http_status")


def read_events(directory):
    archives = [path for path in directory.glob(LOG_NAME + ".*") if path.suffix[1:].isdecimal()]
    paths = [*sorted(archives, key=lambda path: int(path.suffix[1:]), reverse=True), directory / LOG_NAME]
    for path in paths:
        try:
            # Close each file before reading the next so rotation can proceed.
            contents = path.read_bytes()
        except FileNotFoundError:
            continue
        for line in contents.split(b"\n"):
            if not line:
                continue
            try:
                item = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(item, dict):
                yield item


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log-dir", type=Path, help="Structured log directory on this host")
    parser.add_argument("--min-level", choices=LEVELS, default="DEBUG")
    parser.add_argument("--tail", type=int, help="Return only the most recent N matching records")
    for field in FILTERS:
        parser.add_argument("--" + field.replace("_", "-"), type=int if field == "http_status" else str)
    options = parser.parse_args(argv)
    if options.tail is not None and options.tail < 1:
        parser.error("--tail must be positive")
    directory = options.log_dir or Path(os.getenv("TRACELENS_LOG_DIR") or (Settings().data_dir / "logs"))
    filters = {key: value for key in FILTERS if (value := getattr(options, key)) is not None}
    try:
        events = (item for item in read_events(directory)
                  if LEVELS.get(item.get("level"), 0) >= LEVELS[options.min_level]
                  and all(item.get(key) == value for key, value in filters.items()))
        if options.tail is not None:
            events = deque(events, maxlen=options.tail)
        for item in events:
            # Escaping non-ASCII keeps redirected output portable on Windows.
            print(json.dumps(item, separators=(",", ":")))
    except OSError as exc:
        print(f"Unable to read log directory ({type(exc).__name__}): {directory}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

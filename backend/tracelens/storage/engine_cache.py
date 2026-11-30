"""Disposable JSON outputs for the platform's diagnosis engine caches."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


CACHE_LABELS = {
    "trajdebug": "TrajDebug-S",
    "agentdebugx": "AgentDebugX-S",
    "chief": "CHIEF-S",
    "trace": "TRACE-S",
}


def cache_directory(data_dir, engine):
    if engine == "trajdebug":
        return data_dir / "trajdebug" / "cache"
    return data_dir / "diagnosis" / "cache" / engine


def read_engine_report(path):
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return report if isinstance(report, dict) else None


def write_engine_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".entry-", suffix=".tmp",
                                encoding="utf-8", mode="w", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(report, handle, ensure_ascii=False)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

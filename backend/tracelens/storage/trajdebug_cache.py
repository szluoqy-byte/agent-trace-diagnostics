"""Inspect and clear this workspace's disposable TrajDebug cache."""

import os
import shutil
import stat

from filelock import FileLock

from tracelens.diagnosis.modes import LEGACY_DEFAULT_MODE, MODE_ENGINES


class CacheInUse(ValueError):
    pass


def _ignore_missing(error):
    if not isinstance(error, FileNotFoundError):
        raise error


def _usage(*paths):
    files = size_bytes = 0
    for path in paths:
        for directory, _, names in os.walk(path, onerror=_ignore_missing):
            for name in names:
                try:
                    info = os.lstat(os.path.join(directory, name))
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    files += 1
                    size_bytes += info.st_size
    return {"files": files, "size_bytes": size_bytes}


def _uses_cache(db):
    diagnoses = db.execute(
        """SELECT COALESCE(json_extract(
                       CASE WHEN r.id IS NULL THEN s.config ELSE r.config END,
                       '$.diagnosis_mode'), ?) AS mode
           FROM jobs j JOIN traces t ON t.id=j.trace_id
           LEFT JOIN run_attempts a ON a.job_id=j.id
           LEFT JOIN analysis_runs r ON r.id=a.run_id
           LEFT JOIN standalone_job_configs s ON s.job_id=j.id
           WHERE j.status='running' AND j.mode='live'
             AND json_extract(t.data, '$.outcome') IS NOT 'succeeded'""",
        (LEGACY_DEFAULT_MODE,),
    )
    if any("trajdebug" in MODE_ENGINES.get(row["mode"], ()) for row in diagnoses):
        return True
    return db.execute(
        """SELECT 1 FROM feedback_runs f JOIN jobs j ON j.id=f.job_id
           WHERE f.status='running' AND json_extract(j.result, '$.algorithm')='TrajDebug'
             AND NOT EXISTS (SELECT 1 FROM json_each(j.result, '$.engine_runs'))
           LIMIT 1"""
    ).fetchone() is not None


class TrajDebugCache:
    def __init__(self, store):
        self.store = store
        self.root = store.path.parent / "trajdebug"
        self.active = self.root / "cache"
        self.pending = self.root / ".cache-clearing"

    def _check_paths(self):
        for path in (self.root, self.active, self.pending):
            if path.is_symlink() or (path.exists() and not path.is_dir()):
                raise OSError("Unexpected TrajDebug cache directory")

    def usage(self):
        self._check_paths()
        return _usage(self.active, self.pending)

    def _remove_pending(self):
        usage = _usage(self.pending)
        if self.pending.is_dir():
            shutil.rmtree(self.pending)
        return usage

    def clear(self):
        self._check_paths()
        if not self.root.is_dir():
            return {"files": 0, "size_bytes": 0}
        with FileLock(str(self.root / ".cache-maintenance.lock"), timeout=0):
            removed = self._remove_pending()
            # Both queue claims take a write transaction before starting workers.
            # Rotate under that same lock, then remove detached files outside SQLite.
            with self.store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if self.active.is_dir():
                    if _uses_cache(db):
                        raise CacheInUse("TrajDebug-S 正在诊断或生成建议，请等待完成后再清理。")
                    self.active.rename(self.pending)
            current = self._remove_pending()
            return {key: removed[key] + current[key] for key in removed}

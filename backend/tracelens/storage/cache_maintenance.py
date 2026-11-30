"""Inspect and clear this workspace's disposable engine caches."""

import os
import shutil
import stat

from filelock import FileLock

from tracelens.diagnosis.modes import LEGACY_DEFAULT_MODE, MODE_ENGINES
from tracelens.storage.engine_cache import CACHE_LABELS, cache_directory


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


def _uses_cache(db, engine):
    diagnoses = db.execute(
        """SELECT COALESCE(json_extract(
                       CASE WHEN r.id IS NULL THEN s.config ELSE r.config END,
                       '$.diagnosis_mode'), ?) AS mode,
                  json_extract(t.data, '$.outcome') AS outcome
           FROM jobs j JOIN traces t ON t.id=j.trace_id
           LEFT JOIN run_attempts a ON a.job_id=j.id
           LEFT JOIN analysis_runs r ON r.id=a.run_id
           LEFT JOIN standalone_job_configs s ON s.job_id=j.id
           WHERE j.status='running' AND j.mode='live'""",
        (LEGACY_DEFAULT_MODE,),
    )
    for row in diagnoses:
        running = ("trace",) if row["outcome"] == "succeeded" else MODE_ENGINES.get(row["mode"], ())
        if engine in running:
            return True
    if engine != "trajdebug":
        return False
    return db.execute(
        """SELECT 1 FROM feedback_runs f JOIN jobs j ON j.id=f.job_id
           WHERE f.status='running' AND json_extract(j.result, '$.algorithm')='TrajDebug'
             AND NOT EXISTS (SELECT 1 FROM json_each(j.result, '$.engine_runs'))
           LIMIT 1"""
    ).fetchone() is not None


class CacheMaintenance:
    def __init__(self, store, engine):
        self.store = store
        self.engine = engine
        self.active = cache_directory(store.path.parent, engine)
        self.root = self.active.parent
        self.pending = self.root / f".{self.active.name}-clearing"
        self.lock = self.root / f".{self.active.name}-maintenance.lock"

    def _check_paths(self):
        roots = (self.root,) if self.engine == "trajdebug" else (self.root.parent, self.root)
        for path in (*roots, self.active, self.pending):
            if path.is_symlink() or (path.exists() and not path.is_dir()):
                raise OSError("Unexpected engine cache directory")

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
        with FileLock(str(self.lock), timeout=0):
            removed = self._remove_pending()
            # Both queue claims take a write transaction before starting workers.
            # Rotate under that same lock, then remove detached files outside SQLite.
            with self.store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if self.active.is_dir():
                    if _uses_cache(db, self.engine):
                        label = CACHE_LABELS[self.engine]
                        raise CacheInUse(f"{label} 正在运行，请等待完成后再清理。")
                    self.active.rename(self.pending)
            current = self._remove_pending()
            return {key: removed[key] + current[key] for key in removed}

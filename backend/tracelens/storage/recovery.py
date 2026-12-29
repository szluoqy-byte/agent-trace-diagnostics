"""Queue-owner recovery. Never replay terminal, draft, or human-paused work."""

import sqlite3

from tracelens.observability import log_event, log_exception


TABLES = {"diagnosis": "jobs", "inspection": "inspection_items", "task_improvement": "task_improvements"}
MAX_INTERRUPTIONS = 2


def busy(exc):
    return isinstance(exc, sqlite3.OperationalError) and (
        getattr(exc, "sqlite_errorcode", 0) & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
        or str(exc).lower() in ("database is locked", "database table is locked"))


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS queue_interruptions (
        kind TEXT NOT NULL, item_id TEXT NOT NULL, count INTEGER NOT NULL, PRIMARY KEY(kind, item_id))""")
    for kind, table in TABLES.items():
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS clear_{table}_interruptions AFTER UPDATE OF status ON {table}
            WHEN NEW.status NOT IN ('running','queued')
            BEGIN DELETE FROM queue_interruptions WHERE kind='{kind}' AND item_id=NEW.id; END""")


def unreadable(db, kind, item_id, exc):
    """Quarantine one invalid snapshot instead of reclaiming the same head forever."""
    log_exception("queue.snapshot_invalid", exc, operation=kind, job_id=item_id)
    db.execute(f"UPDATE {TABLES[kind]} SET status='failed',error=? WHERE id=? AND status='queued'",
               ("任务快照无法读取，请检查数据或重新创建任务。", item_id))


def fail_running(store, kind, item, message):
    """Last resort for a failure outside the regular result serializer."""
    table = TABLES[kind]
    suffix, params = (" AND attempts=?", (item["attempts"] + 1,)) if kind != "task_improvement" else ("", ())
    fields = ",stage='运行中断'" if kind == "diagnosis" else ""
    with store.write() as db:
        db.execute(f"UPDATE {table} SET status='failed',error=?{fields} WHERE id=? AND status='running'{suffix}",
                   (message, item["id"], *params))


def recover(store, *, resume, stamp):
    counts = {}
    with store.write() as db:
        for kind, table in TABLES.items():
            rows = db.execute(f"""SELECT i.id,COALESCE(q.count,0) FROM {table} i
                LEFT JOIN queue_interruptions q ON q.kind=? AND q.item_id=i.id
                WHERE i.status='running'""", (kind,)).fetchall()
            counts[kind] = len(rows)
            for item_id, count in rows:
                # Mark failed inside this transaction first. This lets discovery/advice
                # re-use manual retry's snapshot checks without seeing itself as active.
                message = "服务重启导致任务中断，可重试。" if not resume else "任务多次中断，已停止自动恢复，请检查服务后重试。"
                extra = ",stage='运行中断',updated_at=?" if kind == "diagnosis" else ""
                params = (message, stamp, item_id) if extra else (message, item_id)
                db.execute(f"UPDATE {table} SET status='failed',error=?{extra} WHERE id=?", params)
                if not resume or count >= MAX_INTERRUPTIONS:
                    continue
                if kind == "task_improvement":
                    try:
                        store.retry_improvement(item_id, db=db)
                    except (LookupError, ValueError, TypeError) as exc:
                        log_exception("queue.resume_rejected", exc, level="WARNING", report_id=item_id)
                        db.execute("""UPDATE task_improvements SET error=? WHERE id=?""",
                                   ("无法恢复原任务，请核对分析范围、证据和当前生效版本。", item_id))
                        continue
                else:
                    fields = ",stage='等待恢复',progress=0" if kind == "diagnosis" else ""
                    db.execute(f"UPDATE {table} SET status='queued',error=NULL{fields} WHERE id=?", (item_id,))
                db.execute("INSERT INTO queue_interruptions VALUES (?,?,?)", (kind, item_id, count + 1))
                log_event("queue.resumed", operation=kind, job_id=item_id, attempt=count + 1)
        feedback = db.execute("""UPDATE feedback_runs SET status='failed',error='单条改进建议已停止生成',
            updated_at=? WHERE status IN ('queued','running')""", (stamp,)).rowcount
    return {"recovered_jobs": counts["diagnosis"], "recovered_inspections": counts["inspection"],
            "recovered_improvements": counts["task_improvement"], "recovered_feedback": feedback}

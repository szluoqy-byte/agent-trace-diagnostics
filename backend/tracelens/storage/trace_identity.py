"""Keep capture identity separate from historical, verdict-dependent import hashes."""

import json

from tracelens.trajectories.identity import has_source, legacy_fingerprint, source_digest


SCHEMA = """
CREATE TABLE IF NOT EXISTS trace_sources (
    trace_id TEXT PRIMARY KEY REFERENCES traces(id) ON DELETE CASCADE,
    digest TEXT);
CREATE INDEX IF NOT EXISTS trace_sources_digest ON trace_sources(digest);
"""


def backfill_sources(db):
    """Index each pre-upgrade row once. NULL marks a legacy message-only import.

    Do not rewrite traces.hash or historical aliases. Several saved records can
    legitimately refer to one capture with different frozen diagnosis histories.
    """
    rows = db.execute("""SELECT t.id, t.data FROM traces t
        WHERE NOT EXISTS (SELECT 1 FROM trace_sources s WHERE s.trace_id=t.id)""")
    for row in rows:
        data = json.loads(row["data"])
        digest = source_digest(data) if has_source(data) else None
        db.execute("INSERT INTO trace_sources VALUES (?,?)", (row["id"], digest))


def matching_source(db, digest, trace):
    """Prefer the requested verdict among old duplicates. Never follow old aliases."""
    existing = db.execute("""SELECT t.id, json_extract(t.data,'$.outcome') AS outcome
        FROM trace_sources s JOIN traces t ON t.id=s.trace_id WHERE s.digest=?
        ORDER BY outcome=? DESC, COALESCE(json_extract(t.data,'$.business_revision'),0) DESC,
                 t.created_at DESC, t.id LIMIT 1""", (digest, trace.outcome)).fetchone()
    if existing or not trace.deepagent:
        return existing
    if not db.execute("SELECT 1 FROM trace_sources WHERE digest IS NULL LIMIT 1").fetchone():
        return None

    # Early DeepAgent imports had only projected messages. Their current hash
    # reflects any verdict edit. Restore only an unambiguous, still-missing source.
    hashes = [legacy_fingerprint(trace.model_copy(update={"outcome": verdict}))
              for verdict in ("failed", "succeeded", "unknown")]
    matches = db.execute("""SELECT t.id, json_extract(t.data,'$.outcome') AS outcome
        FROM traces t JOIN trace_sources s ON s.trace_id=t.id
        WHERE t.hash IN (?,?,?) AND s.digest IS NULL AND json_extract(t.data,'$.dataset')='deepagent'
          AND json_extract(t.data,'$.deepagent') IS NULL""", hashes).fetchall()
    if len(matches) != 1:
        return None
    previous = matches[0]
    db.execute("""UPDATE traces SET data=json_set(data,'$.deepagent',json(?),'$.agent_identity',json(?))
                  WHERE id=?""", (trace.deepagent.model_dump_json(),
                                  trace.agent_identity.model_dump_json() if trace.agent_identity else 'null',
                                  previous['id']))
    db.execute("UPDATE trace_sources SET digest=? WHERE trace_id=?", (digest, previous["id"]))
    return previous

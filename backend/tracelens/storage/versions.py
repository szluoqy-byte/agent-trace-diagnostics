"""Release ownership is a trace attribute. Discovery and tracking use the same Agent key."""

import json

from tracelens.quality.standards import agent_key

KEY = "json_extract(t.data,'$.agent_identity.key')"
VERSION = "COALESCE(json_extract(t.data,'$.agent_version'),'')"
SCHEMA = """
CREATE INDEX IF NOT EXISTS trace_agent_version ON traces(
    json_extract(data,'$.agent_identity.key'), COALESCE(json_extract(data,'$.agent_version'),''), created_at DESC);
"""


def public_agent(key):
    return agent_key({'key': key})


def task_versions(rows):
    versions = dict.fromkeys((row['agent_name'] or '未识别 Agent',
                              row['agent_version'] if 'agent_version' in row.keys() else '') for row in rows)
    return [{'name': name, 'agent_version': version or ''} for name, version in versions]


def catalog(db, ids=None):
    """Return opaque identities, including distinct Agents with the same display name."""
    where = '' if ids is None else 'WHERE t.id IN (SELECT value FROM json_each(?))'
    result = {}
    for row in db.execute(f"""SELECT {KEY} identity_key, {VERSION} agent_version,
        json_extract(t.data,'$.agent_identity.name') name, COUNT(*) n, MIN(t.rowid) first_seen
        FROM traces t {where} GROUP BY {KEY},{VERSION}
        ORDER BY agent_version='' ASC, first_seen DESC""", () if ids is None else (json.dumps(ids),)):
        key = public_agent(row['identity_key'])
        item = result.setdefault(key, {'key': key, 'name': row['name'] or '未识别 Agent', 'count': 0, 'versions': []})
        item['count'] += row['n']
        item['versions'].append({'name': row['agent_version'], 'count': row['n']})
    return sorted(result.values(), key=lambda item: (item['key'] == 'unknown', -item['count'], item['name'], item['key']))


def version_rows(db, ids, *, details=False):
    from tracelens.storage.tasks import LATEST_TRACE_JOB, _TRACE_FORMAT
    fields = f""", t.title, {_TRACE_FORMAT} input_format,
        json_extract(t.data,'$.outcome') outcome,json_extract(t.data,'$.agent_identity.name') agent_name,
        json_extract(t.data,'$.linear_error') linear_error,
        COALESCE((SELECT status FROM jobs WHERE id=({LATEST_TRACE_JOB})), 'pending') diagnosis""" if details else ''
    return [dict(r) for r in db.execute(f"""SELECT t.id, agent_key({KEY}) agent, {VERSION} agent_version {fields}
        FROM traces t WHERE t.id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),))]


class VersionStore:
    def agent_catalog(self, task_id=None):
        with self.connect() as db:
            ids = None if task_id is None else [r[0] for r in db.execute(
                'SELECT trace_id FROM task_traces WHERE task_id=?', (task_id,))]
            return catalog(db, ids)

    def set_agent_version(self, expected, agent_version):
        """One atomic edit across pages. Neither verdicts nor source fingerprints are rewritten."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = version_rows(db, list(expected))
            if len(rows) != len(expected) or any(expected[r['id']] != r['agent_version'] for r in rows):
                raise ValueError('所选轨迹已删除或版本已更改，请刷新后重新选择。')
            ids = [r['id'] for r in rows if r['agent_version'] != agent_version]
            if agent_version:
                db.execute("""UPDATE traces SET data=json_set(data,'$.agent_version',?)
                    WHERE id IN (SELECT value FROM json_each(?))""", (agent_version, json.dumps(ids)))
            else:
                db.execute("""UPDATE traces SET data=json_remove(data,'$.agent_version')
                    WHERE id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),))
            return {'updated': len(ids), 'agent_version': agent_version}

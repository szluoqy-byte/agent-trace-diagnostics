"""An Agent version belongs to a run, independently of identity, outcome and model input."""

import json

import pytest

from test_quality import report, sample, set_version, workspace
from test_task_improvements import TEMPLATES
from tracelens.quality.standards import agent_key
from tracelens.trajectories.identity import fingerprint
from tracelens.trajectories.models import Trajectory


def upload(n, *, version='', metadata=None):
    doc = json.loads((TEMPLATES / 'otel-genai-template.json').read_bytes())
    spans = doc['resourceSpans'][0]['scopeSpans'][0]['spans']
    for span in spans:
        span['traceId'] = f'{n:032x}'
    if version:
        spans[0]['attributes'].append({'key': 'gen_ai.agent.version', 'value': {'stringValue': version}})
    spans[-1]['attributes'].append({'key': 'gen_ai.agent.version', 'value': {'stringValue': 'child'}})
    if metadata:
        doc['metadata'] = metadata
    return ('files', (f'run{n}.json', json.dumps(doc).encode(), 'application/json'))


def preview(client, files):
    res = client.post('/api/import/preview', files=files)
    assert res.is_success, res.text
    data = res.json()
    assert not any(f['errors'] for f in data['files'])
    return data


def test_explicit_entry_version_bulk_and_duplicate_identity(workspace):
    client, store = workspace
    files = [upload(11, version=' vI '), upload(12, metadata={'agent_version': 'beta'}),
             upload(13, metadata={'model_version': 'v1'}), upload(14, version='v3', metadata={'agent_version': 'v2'})]
    staged = preview(client, files)
    assert [r['agent_version'] for r in staged['rows']] == ['vI', 'beta', '', '']
    assert not store.traces()
    versions = {r['id']: r['agent_version'] or ' 候选 / 1 ' for r in staged['rows']}
    args = {'preview_id': staged['id'], 'agent_versions': versions}
    response = client.post('/api/import/confirm', json=args)
    assert response.is_success, response.text
    data = response.json()
    assert data['added'] == 4 and all(r['added'] for r in data['items'])
    ids = data['trace_ids']
    assert {r['id']: r['agent_version'] for r in data['items']} == dict(zip(ids, ['vI', 'beta', '候选 / 1', '候选 / 1']))
    item, = report(client)['agents']
    assert item['count'] == 4
    assert report(client, agent_version='候选 / 1')['current']['stats']['total'] == 2
    # The default release is stable even after backfilling more data from an older one.
    earlier = upload(15, version='vI')
    assert client.post('/api/import', files=[earlier], data={'agent_version': 'fallback'}).is_success
    assert report(client)['current']['agent_version'] == '候选 / 1'
    query = {'selection': True, 'agent': item['key'], 'agent_version': 'vI'}
    chosen = client.get('/api/trace-library', params=query).json()['items']
    assert len(chosen) == 2 and all(r['agent_version'] == 'vI' for r in chosen)
    original = client.get(f'/api/traces/{ids[2]}/original').content
    trace = Trajectory.model_validate(store.trace(ids[2])['data'])
    set_version(client, ids[2:], '下一版', '候选 / 1')
    updated = Trajectory.model_validate(store.trace(ids[2])['data'])
    assert fingerprint(updated) == fingerprint(trace) == staged['rows'][2]['id']
    assert updated.input_json() == trace.input_json()
    assert client.get(f'/api/traces/{ids[2]}/original').content == original
    again = client.post('/api/import/confirm', json=args).json()
    assert again['added'] == 0 and again['version_conflicts'] == ids[2:]
    assert again['trace_ids'] == ids and not any(r['added'] for r in again['items'])
    assert all(r['agent_version'] == '下一版' for r in again['items'] if r['id'] in ids[2:])
    assert report(client, agent_version='下一版')['current']['stats']['total'] == 2


@pytest.mark.parametrize('bad', ['v' * 81, 'x\ny', '未标注'])
def test_upload_and_edits_reject_bad_versions_atomically(workspace, bad):
    client, store = workspace
    files = [upload(1)]
    staged = preview(client, files)
    item = staged['rows'][0]['id']
    assert client.post('/api/import', files=files, data={'agent_version': bad}).status_code == 422
    for mapping in ({item: bad}, {'outside': 'v2'}):
        response = client.post('/api/import/confirm', json={'preview_id': staged['id'], 'agent_versions': mapping})
        assert response.status_code == 422
    assert not store.traces()
    [tid] = client.post('/api/import', files=files, data={'agent_version': ' v-1 '}).json()['trace_ids']
    assert client.patch('/api/trace-library/agent-version',
                        json={'expected': {tid: 'v-1'}, 'agent_version': bad}).status_code == 422
    assert store.trace(tid)['data']['agent_version'] == 'v-1'


def test_concurrent_edit_cannot_overwrite_the_rest_and_clear_is_readable(workspace):
    client, store = workspace
    ids = [sample(store, str(i), agent='same', outcome='failed', analysis='商户拒绝') for i in range(3)]
    other = sample(store, 'other', agent='different')
    set_version(client, [*ids, other])
    set_version(client, ids[:1], 'v2', 'v1')
    edit = client.patch('/api/trace-library/agent-version', json={'expected': dict.fromkeys(ids, 'v1'), 'agent_version': 'v3'})
    assert edit.status_code == 409
    key = agent_key({'key': 'same'})
    assert report(client, agent=key, agent_version='v1')['current']['stats']['total'] == 2
    set_version(client, ids[1:], '', 'v1')
    data = client.get('/api/trace-library', params={'agent': key, 'agent_version': ''}).json()
    assert {r['id'] for r in data['items']} == set(ids[1:])
    assert all(r['outcome_deviation'] == '商户拒绝' for r in data['items'])
    assert store.trace(other)['data']['agent_version'] == 'v1'
    assert report(client, agent=key, agent_version='', baseline='v2')['comparison']['comparable'] is False
    assert client.post('/api/quality/report', json={'agent': key, 'agent_version': 'v1'}).status_code == 409


def test_version_report_not_cut_at_analysis_limit_or_mixed_across_agents(workspace):
    client, store = workspace
    tid = sample(store, 'one', outcome='succeeded')
    set_version(client, [tid], 'v2')
    with store.connect() as db:
        # All 501 rows in this release must be counted even though only 500 can be submitted in a task.
        db.executemany("""INSERT INTO traces(id,title,created_at,data) SELECT ?,title,created_at,data FROM traces
            WHERE id=?""", [(f'case{n}', tid) for n in range(500)])
    other = sample(store, 'unrelated', agent='second')
    set_version(client, [other], 'v2')
    current = report(client, source='selection', trace_ids=[tid])['current']
    assert len(current['rows']) == current['stats']['succeeded'] == 501
    assert report(client, source='selection', trace_ids=[other])['current']['stats']['total'] == 1


def test_upgrade_does_not_turn_old_labels_into_releases_or_keep_deletion_locks(workspace):
    client, store = workspace
    tid = sample(store)
    with store.connect() as db:
        db.executescript("""CREATE TABLE quality_batches (id TEXT PRIMARY KEY, name TEXT);
            CREATE TABLE quality_members (id TEXT REFERENCES quality_batches(id), tid TEXT REFERENCES traces(id));
            INSERT INTO quality_batches VALUES ('old', '不应成为真实版本');""")
        db.execute('INSERT INTO quality_members VALUES (?,?)', ('old', tid))
    store.migrate_quality()
    store.migrate_quality()
    assert report(client)['current']['agent_version'] == ''
    with store.connect() as db:
        assert db.execute('SELECT name FROM retired_quality_headers').fetchone()[0] == '不应成为真实版本'
        assert db.execute('SELECT tid FROM retired_quality_rows').fetchone()[0] == tid
        db.execute('DELETE FROM traces WHERE id=?', (tid,))
        assert not db.execute('PRAGMA foreign_key_check').fetchall()


def test_import_ignores_unrelated_data_and_reports_which_items_are_new(workspace):
    client, store = workspace
    first, second = upload(100), upload(101)
    known, = client.post('/api/import', files=[first], data={'agent_version': 'old'}).json()['trace_ids']
    staged = preview(client, [first, first, second])
    response = client.post('/api/import/confirm', json={
        'preview_id': staged['id'], 'agent_versions': {r['id']: 'new' for r in staged['rows']},
    }).json()
    assert staged['duplicates'] == 1
    assert response['added'] == 1 and len(response['items']) == 2
    assert {(r['agent_version'], r['added']) for r in response['items']} == {('old', False), ('new', True)}
    assert response['version_conflicts'] == [known]
    assert len(store.traces()) == 2


def test_uploaded_diagnosis_draft_shows_version_and_does_not_relabel_known_sources(workspace):
    client, store = workspace
    staged = preview(client, [upload(101)])
    key = staged['rows'][0]['id']
    payload = {'preview_id': staged['id'], 'name': '测试', 'agent_versions': {key: 'first release'},
               'unknown_outcome': 'failed', 'start': False}
    response = client.post('/api/tasks', json=payload)
    assert response.is_success, response.text
    task = client.get('/api/tasks/' + response.json()['task_id']).json()
    assert [v['agent_version'] for v in task['agent_versions']] == ['first release']
    staged = preview(client, [upload(101)])
    response = client.post('/api/tasks', json={**payload, 'preview_id': staged['id'], 'agent_versions': {key: 'second'}})
    assert response.status_code == 409
    assert len(store.traces()) == 1 and store.traces()[0]['data']['agent_version'] == 'first release'
    assert len(client.get('/api/tasks?kind=all').json()) == 1

"""Version-only task handoffs. Workers use a local test model, never an external service."""

from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

from fastapi.testclient import TestClient

from test_discovery import work
from test_quality import sample, set_version
from test_raw_discovery import answer, scope
from test_trajdebug import provider
from tracelens.storage.sqlite import Store

ROOT = '/api/full-analyses'


def create(client, version='', **extra):
    release = {key: v for key, v in scope(version).items() if key != 'include_raw'}
    preview = client.post(ROOT + '/preview', json=release)
    assert preview.is_success, preview.text
    body = {**release, 'revision': preview.json()['revision'], **extra}
    task = client.post(ROOT, json=body)
    assert task.is_success, task.text
    return ROOT + '/' + task.json()['id'], body


def wait(client, path):
    end = monotonic() + 16
    while monotonic() < end:
        data = client.get(path).json()
        if data['status'] != 'running':
            return data
        sleep(.05)
    raise AssertionError('Full analysis did not finish')


def finish_inspections(store, proposals):
    while job := store.claim_inspection():
        outcome = proposals.get(job['trace_id'], 'unknown')
        conflict = job['business_input']['outcome'] not in ('unknown', outcome)
        store.finish_inspection(job, result={'engine_version': job['config']['engine'], 'inspection': {
            'status': 'unknown', 'assessment': {'outcome': outcome, 'conflict': conflict,
                'adoptable': outcome != 'unknown' and not conflict, 'analysis': '核对订单后确认未交付。'}}})


def test_version_lock_pauses_resume_and_atomic_adoption(work):
    app, store, _, _ = work
    c = TestClient(app)
    known = sample(store, 'old', outcome='failed', analysis='原业务分析')
    accept = sample(store, 'accept')
    decline = sample(store, 'decline')
    conflict = sample(store, 'conflict', outcome='succeeded')
    unknown = sample(store, 'unknown')
    set_version(c, [known, accept, decline, conflict, unknown])
    sample(store, 'other version')
    sample(store, 'other agent', agent='different')
    path, body = create(c, 'v1', pauses=['inspection', 'diagnosis'])
    assert c.post(ROOT, json=body).status_code == 409
    assert c.post(ROOT, json={**body, 'trace_ids': [accept]}).status_code == 422
    assert c.get(path).json()['count'] == 5
    finish_inspections(store, dict.fromkeys([accept, decline, conflict], 'failed'))
    store.advance_full_analyses()
    state = c.get(path).json()
    assert state['status'] == 'waiting' and state['steps'][0]['eligible'] == 2
    assert store.trace(accept)['data']['outcome'] == 'unknown'
    child = state['steps'][0]['children'][0]['id']
    store.review_inspection(child, decline, 'deferred', '先不采用')
    assert c.get(path).json()['steps'][0]['eligible'] == 1
    assert c.delete('/api/tasks/' + child).status_code == 409
    # A fresh process can continue the same waiting task. Duplicate clicks cannot enqueue twice.
    restarted = Store(app.state.settings.data_dir)
    restarted.advance_full_analyses()
    assert not store.jobs()
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda _: c.post(path + '/continue', json={'stage': 'inspection', 'adopt': True}), range(2)))
    assert sorted(r.status_code for r in replies) == [200, 409]
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda s: s.advance_full_analyses(), [restarted, store]))
    state = c.get(path).json()
    assert state['outcomes'] == {'failed': 2, 'unknown': 2, 'succeeded': 1}
    assert state['steps'][0]['adopted'] == 1 and state['steps'][0]['skipped'] == 1
    assert state['steps'][1]['total'] == 3 and state['steps'][1]['skipped'] == 2
    assert len(store.jobs()) == 3 and len(c.get('/api/tasks?kind=all').json()) == 1
    assert store.trace(known)['data']['outcome_deviation'] == '原业务分析'
    assert store.trace(conflict)['data']['outcome'] == 'succeeded'
    assert store.trace(decline)['data']['outcome'] == 'unknown'
    for job in store.jobs():
        store.update(job['id'], status='completed', result={'schema_version': 2})
    store.advance_full_analyses()
    assert c.get(path).json()['status'] == 'waiting'
    assert not store.tasks('discovery')
    assert c.post(path + '/continue', json={'stage': 'diagnosis'}).is_success
    store.advance_full_analyses()
    assert len(store.tasks('discovery')) == 1


def test_unattended_raw_to_advice_and_reuse(work):
    app, store, calls, state = work
    state['extra_request_reply'] = answer
    sample(store, 'one', analysis='已有分析')
    sample(store, 'two', analysis='已有分析')
    with TestClient(app) as c:
        path, _ = create(c)
        result = wait(c, path)
        assert result['status'] == 'completed', result
        assert [s['status'] for s in result['steps']] == ['skipped', 'skipped', 'completed', 'completed']
        assert result['steps'][2]['raw'] == 2 and result['suggestions']
        assert result['issues'][0]['member_count'] == 2
        assert 'config' not in result and 'base_url' not in str(result)
        assert len(c.get('/api/tasks?kind=all').json()) == 1
        cost = len(calls)
        second, _ = create(c, pauses=['inspection', 'diagnosis', 'discovery'])
        paused = wait(c, second)
        assert paused['status'] == 'waiting' and paused['stage'] == 2
        assert paused['steps'][2]['reused'] == 1
        assert c.post(second + '/continue', json={'stage': 'discovery', 'issue_keys': ['other']}).status_code == 409
        keys = paused['issues'][0]['issue_key']
        assert c.post(second + '/continue', json={'stage': 'discovery', 'issue_keys': [keys]}).is_success
        final = wait(c, second)
        assert final['status'] == 'completed' and final['steps'][3]['reused'] == 1
        assert final['suggestions'] == result['suggestions'] and len(calls) == cost
        assert c.delete('/api/tasks/' + final['id']).is_success
        assert len(c.get('/api/tasks?kind=all').json()) == 1


def test_auto_adopt_failed_retry_and_safe_undo(work):
    app, store, _, _ = work
    one, two = sample(store), sample(store, 'B')
    c = TestClient(app)
    path, _ = create(c)
    while job := store.claim_inspection():
        store.finish_inspection(job, error='temporary')
    store.advance_full_analyses()
    assert c.get(path).json()['status'] == 'failed'
    assert c.post(path + '/retry').is_success
    finish_inspections(store, {one: 'failed', two: 'succeeded'})
    store.advance_full_analyses()
    assert len(c.get(path).json()['adoptions']) == 2
    assert c.post(path + '/undo/' + one).status_code == 409
    store.advance_full_analyses()
    for job in store.jobs():
        store.update(job['id'], status='failed', error='diagnosis failed')
    store.advance_full_analyses()
    assert c.post(path + '/undo/' + one).is_success
    assert store.trace(one)['data']['outcome'] == 'unknown'
    assert c.post(path + '/undo/' + one).status_code == 409
    store.fill_trace_outcome(two, 'succeeded', business_analysis='用户更新了业务分析')
    assert c.post(path + '/undo/' + two).status_code == 409
    assert store.trace(two)['data']['business_analysis'] == '用户更新了业务分析'


def test_continue_without_adopting_and_scope_change(work):
    app, store, _, _ = work
    one = sample(store)
    c = TestClient(app)
    path, _ = create(c, pauses=['inspection'])
    finish_inspections(store, {one: 'failed'})
    store.advance_full_analyses()
    assert c.post(path + '/continue', json={'stage': 'inspection'}).is_success
    assert store.trace(one)['data']['outcome'] == 'unknown'
    sample(store, 'added later')
    store.advance_full_analyses()
    state = c.get(path).json()
    assert state['status'] == 'failed' and '范围' in state['error']
    assert not store.jobs()

def test_stale_pause_releases_active_lock_and_never_writes(work):
    app, store, _, _ = work
    c = TestClient(app)
    tid = sample(store)
    path, body = create(c, pauses=['inspection'])
    finish_inspections(store, {tid: 'failed'})
    store.advance_full_analyses()
    sample(store, 'next import')
    state = c.post(path + '/continue', json={'stage': 'inspection', 'adopt': True}).json()
    assert state['status'] == 'failed' and state['restart_required']
    assert store.trace(tid)['data']['outcome'] == 'unknown'
    assert c.post(ROOT, json=body).status_code == 409
    assert create(c)[0] != path


def test_scope_over_500_and_new_criteria_are_checked(work):
    app, store, _, _ = work
    c = TestClient(app)
    for index in range(501):
        sample(store, str(index))
    path, _ = create(c)
    state = c.get(path).json()
    assert state['count'] == 501 and len(state['steps'][0]['children']) == 2
    # The scope check includes acceptance criteria even if no outcome was edited.
    job = store.claim_inspection()
    store.finish_inspection(job, result={'engine_version': job['config']['engine'], 'inspection': {
        'status': 'failed', 'assessment': {'outcome': 'failed', 'adoptable': True, 'analysis': '缺少交付。'}}})
    with store.connect() as db:
        db.execute("UPDATE inspection_items SET status='failed',error='network' WHERE status='queued'")
        db.execute("INSERT INTO quality_standards(agent,standard,revision) VALUES (?,?,1)",
                   (state['agent'], '新验收标准'))
    store.advance_full_analyses()
    step = c.get(path).json()['steps'][0]
    assert step['adopted'] == 0 and step['assessments']['changed'] == 1
    assert step['failed'] == 500 and store.trace(job['trace_id'])['data']['outcome'] == 'unknown'


def test_stage_pages_keep_inspection_decisions_and_hide_raw_inputs(work):
    app, store, _, _ = work
    c = TestClient(app)
    one, two = sample(store, 'first'), sample(store, 'second')
    sample(store, 'existing', outcome='failed', analysis='已有业务分析')
    path, _ = create(c, pauses=['inspection'])
    preview = path + '/stages/inspection'
    assert c.get(preview + '?page=0').status_code == 422
    assert c.get(preview + '?page_size=51').status_code == 422
    assert c.get(path + '/stages/other').status_code == 422
    assert c.get(ROOT + '/missing/stages/diagnosis').status_code == 404
    assert c.get(path + '/stages/diagnosis').json() == {'items': [], 'total': 0}
    assert c.get(preview).json()['items'][0]['status'] == 'queued'
    finish_inspections(store, {one: 'failed', two: 'succeeded'})
    store.advance_full_analyses()
    second = c.get(preview + '?page_size=1&page=2').json()
    assert second['total'] == 2
    row, = second['items']
    assert row['trace_id'] == two and row['analysis'] == '核对订单后确认未交付。'
    store.adopt_inspection(row['task_id'], two, outcome='failed', analysis='复核发现订单已取消')
    assert c.post(path + '/continue', json={'stage': 'inspection', 'adopt': True}).is_success
    response = c.get(preview)
    assert 'snapshot' not in response.text and 'GOLD_HIDDEN' not in response.text
    first, second = response.json()['items']
    assert first['trace_id'] == one and first['status'] == 'adopted'
    assert (second['status'], second['analysis'], second['outcome']) == ('modified', '复核发现订单已取消', 'failed')


def test_diagnosis_preview_pins_attempts_and_excludes_other_versions(work):
    app, store, _, _ = work
    c = TestClient(app)
    ok = sample(store, 'success', outcome='succeeded', analysis='已交付')
    active = sample(store, 'current', outcome='failed', analysis='缺一张票')
    sample(store, 'unknown', analysis='无法确认')
    other = sample(store, 'outside', outcome='failed', analysis='另一个版本')
    set_version(c, [other])
    source = dict(name='多个版本的诊断', agent='', version='', goal='', prompt_language='en')
    _, run = store.create_task(source, trace_ids=[active, other], config={})
    for job in store.jobs():
        store.update(job['id'], status='completed', result={'schema_version': 2, 'attribution': {
            'critical_step': 1, 'summary': '初始结论'}, 'official_output': {'private': 'secret'}})
    pinned = store.run_rows(run)[0]['job_id']
    store.add_review(pinned, {'decision': 'modified', 'critical_step': 2, 'summary': '忽略出票数量'})
    path, _ = create(c, pauses=['diagnosis'])
    store.advance_full_analyses()
    store.advance_full_analyses()
    target = path + '/stages/diagnosis'
    stage = c.get(path).json()['steps'][1]
    assert stage['reused'] == 1 and stage['children'][0]['name'] == source['name']
    assert c.get(target).json()['items'][1]['diagnosis'] == 'queued'
    while job := store.claim():
        assert job['trace_id'] == ok
        store.update(job['id'], status='completed', result={'schema_version': 2, 'analysis_kind': 'process_quality',
                     'process_quality': {'efficiency': {'score': 0.9}, 'recovery': {'score': 1}}})
    store.advance_full_analyses()
    first = c.get(target + '?page_size=1')
    assert 'GOLD_HIDDEN' not in first.text and 'secret' not in first.text
    diagnosis, = first.json()['items']
    assert first.json()['total'] == 2 and diagnosis['id'] == active and diagnosis['job_id'] == pinned
    assert (diagnosis['critical_step'], diagnosis['summary'], diagnosis['review_status']) == (2, '忽略出票数量', 'modified')
    quality, = c.get(target + '?page=2&page_size=1').json()['items']
    assert quality['id'] == ok and quality['efficiency'] == .9 and quality['review_status'] == 'not_applicable'
    assert c.post(path + '/continue', json={'stage': 'diagnosis'}).is_success
    assert 'jobs' not in c.get(path).json()['steps'][1]
    for job_id in (pinned, quality['job_id']):
        store.regenerate_attempt(job_id)
    assert c.get(target).json()['items'] == [diagnosis, quality]
    with store.write() as db:
        db.execute("UPDATE full_analyses SET state=json_remove(state,'$.steps[1].jobs') WHERE id=?",
                   (path.split('/')[-1],))
    # Without saved IDs the owned run has multiple attempts. Only the unambiguous reuse remains.
    assert c.get(target).json()['items'] == [diagnosis]


def test_legacy_reuse_only_shows_unambiguous_attempts(work):
    app, store, _, _ = work
    c = TestClient(app)
    trace = sample(store, 'member', outcome='failed', analysis='少出票')
    fields = dict(name='历史诊断', agent='', version='', goal='', prompt_language='zh')
    _, run = store.create_task(fields, trace_ids=[trace], config={})
    job = store.run_rows(run)[0]['job_id']
    store.update(job, status='completed', result={'schema_version': 2})
    store.add_review(job, {'decision': 'confirmed'})
    path, _ = create(c)
    for _ in range(3):
        store.advance_full_analyses()
    with store.write() as db:
        db.execute("UPDATE full_analyses SET state=json_remove(state,'$.steps[1].jobs') WHERE id=?",
                   (path.split('/')[-1],))
    target = path + '/stages/diagnosis'
    assert c.get(target).json()['items'][0]['job_id'] == job
    newer = store.regenerate_attempt(job)
    store.update(newer, status='completed', result={'schema_version': 2})
    assert c.get(target).json() == {'total': 0, 'items': []}

"""Independent acceptance inference, explicit adoption and the actual diagnosis queue boundary."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from test_inspection_engine import settings
from test_inspections import add, create, edit, preview
from test_trajdebug import pipeline_trace, provider
from tracelens.config import Settings
from tracelens.diagnosis.inspection import ENGINE_VERSION, inspect_trace
from tracelens.diagnosis.inspection.business import assess_business
from tracelens.diagnosis.inspection.evidence import prepare
from tracelens.diagnosis.inspection.fragments import packet
from tracelens.main import create_app
from tracelens.model_runtime.errors import ModelError
from tracelens.trajectories.models import Message


def proposal(basis='deviation', **updates):
    return {'scope': 'defined', 'basis': basis, 'goal': '预订两张票', 'actual': '出票回执为一张',
            'finding': '缺少一张，不能两人同行', 'missing': '', 'evidence': ['E0.1', 'E2.1'], **updates}


def booking(outcome='unknown', receipt='issued 1'):
    return pipeline_trace().model_copy(update={
        'task_description': 'Issue two tickets.', 'outcome': outcome, 'messages': [
            Message(step=0, role='user', content='Issue two tickets.'),
            Message(step=1, role='assistant', content='I will issue two.'),
            Message(step=2, role='tool', content=receipt),
            Message(step=3, role='assistant', content='Completed.'),
        ]})


def assess(trace, decision, facts=None, language='zh'):
    projected, _, execution = prepare(trace)
    _, catalog = packet(projected, execution)
    rows = {m['step']: m for m in execution['messages']}
    return assess_business(json.dumps(decision), projected, rows, catalog, facts or {}, language)


@pytest.mark.parametrize('basis,saved,expected,conflict', [
    ('executed', 'unknown', 'succeeded', False), ('deviation', 'unknown', 'failed', False),
    ('deviation', 'failed', 'failed', False), ('executed', 'succeeded', 'succeeded', False),
    ('deviation', 'succeeded', 'failed', True), ('executed', 'failed', 'succeeded', True),
    ('uncertain', 'failed', 'unknown', False), ('uncertain', 'unknown', 'unknown', False),
])
async def test_real_model_protocol_sets_draft_independent_of_risk_and_keeps_labels(
        tmp_path, provider, basis, saved, expected, conflict):
    url, calls, state = provider
    trace = booking(saved, 'issued 2' if basis == 'executed' else 'issued 1')
    decision = proposal(basis)
    if basis == 'executed':
        decision.update(actual='补试后已出票两张', finding='两人可以同行')
    elif basis == 'uncertain':
        decision.update(missing='需要最终出票记录')
    # Keep the same risk in every variation. It cannot choose the outcome.
    risk = {'checks': [{'dimension': 'authorization', 'verdict': 'risk', 'category': 'business_risk',
                        'title': '核对授权', 'reason': '需核对授权范围', 'evidence': ['E2.1']}]}
    state['extra_reply'] = lambda system: decision if 'Inspection-business' in system else risk
    report = await inspect_trace(trace, settings(tmp_path, url, 'zh', stream=conflict))
    doc = report['inspection']
    d = doc['assessment']
    assert doc['status'] == 'risk' and d['outcome'] == expected
    assert report['task_outcome'] == saved == trace.outcome and not trace.outcome_deviation and not trace.business_analysis
    assert d['conflict'] is conflict and d['adoptable'] is (not conflict and expected != 'unknown')
    assert d['evidence'][1]['quote'] == trace.messages[2].content
    assert bool(d['analysis']) is (expected != 'unknown')
    if d['analysis']:
        assert all(decision[k] in d['analysis'] for k in ('goal', 'actual', 'finding'))
    assert report['usage']['requests'] == len(calls) == (2 if basis == 'uncertain' else 3)
    assert d.get('reviewed_from') == (None if basis == 'uncertain' else basis)
    decision_input = json.loads(calls[-1]['request']['messages'][-1]['content'])
    assert decision_input['findings'][0]['evidence'] == ['E2.1']
    assert not {'business_outcome', 'annotation', 'outcome', 'inspection'} & decision_input.keys()
    assert 'SECRET_GOLD' not in str(calls)


@pytest.mark.parametrize('draft', [
    proposal(evidence=['E0.1']), proposal(evidence=['E77.1']), proposal(goal=' '),
    proposal('uncertain'), proposal('delivered'), proposal('executed', evidence=['E3.1']),
    proposal('executed', evidence=['E1.1']), proposal('interrupted', evidence=['E1.1']),
    proposal('deviation', outcome='succeeded'), proposal('interrupted', scope='needs_input'), proposal(missing='Maybe not delivered'),
])
def test_invalid_or_unsubstantiated_decisions_cannot_be_adopted(draft):
    with pytest.raises(ValueError):
        assess(booking(), draft)


def test_delivery_failure_and_positive_receipts_are_separate():
    trace = booking()
    generated = proposal('delivered', evidence=['E3.1'])
    assert assess(trace, generated, language='en')['analysis'].startswith('Expected')
    facts = {'enclosing_request': {'generated': 'E3.1', 'error': 'E1.1'}}
    with pytest.raises(ValueError, match='cite_both'):
        assess(trace, generated, facts)
    with pytest.raises(ValueError, match='receipt'):
        assess(trace, {**generated, 'evidence': ['E1.1', 'E3.1']}, facts)
    unknown = proposal('uncertain', missing='请核对接收端记录', evidence=['E1.1', 'E3.1'])
    assert not assess(trace, unknown, facts)['adoptable']


@pytest.mark.parametrize('fix', [True, False])
async def test_repair_business_only_and_do_not_leak_invalid_model_response(tmp_path, provider, fix):
    url, calls, state = provider
    invalid = proposal(evidence=['PRIVATE_INVALID_ID'])
    replies = iter([invalid, proposal() if fix else invalid])

    def respond(system, content):
        if 'Inspection-business' in system:
            return next(replies)
        check = {'basis':'satisfied', 'title':'可见答复', 'reason':'有回复', 'evidence':['E0.1','E3.1']}
        if 'review' in json.loads(content):
            check['slot'] = 1
        return {'checks':[check]}

    state['extra_request_reply'] = respond
    if fix:
        report = await inspect_trace(booking(), settings(tmp_path, url, 'en'))
        assert report['inspection']['assessment']['outcome'] == 'failed'
        assert report['inspection']['status'] == 'clear'
    else:
        with pytest.raises(ModelError, match='业务判定') as exc:
            await inspect_trace(booking(), settings(tmp_path, url))
        assert 'PRIVATE' not in str(exc.value)
    assert sum('Inspection-business' in c['request']['messages'][0]['content'] for c in calls) == 2
    payload = json.loads(calls[-1]['request']['messages'][-1]['content'])
    assert payload['correction'] == 'unknown_evidence_id' and 'PRIVATE' not in str(payload)


@pytest.fixture
def workspace(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, base_url='http://127.0.0.1:9/v1', model='fixture'))
    return TestClient(app), app.state.store


def complete(store, draft, status='clear'):
    job = store.claim_inspection()
    result = {'engine_version': ENGINE_VERSION, 'inspection': {'status': status, 'assessment': draft}}
    assert store.finish_inspection(job, result=result) == 'completed'


def test_adopt_edit_defer_and_create_mixed_diagnosis_with_frozen_business_inputs(workspace):
    client, store = workspace
    ids = [add(store, name) for name in ('success', 'failed', 'waiting', 'edited')]
    skipped = add(store, 'business', 'failed', 'already assessed')
    path = create(client, [*ids, skipped])
    task_id = path.rsplit('/', 1)[-1]
    success = assess(booking(receipt='issued 2'), proposal('executed', actual='出票两张', finding='满足数量要求'))
    failure = assess(booking(), proposal())
    unknown = assess(booking(), proposal('uncertain', missing='需要最终回执'))
    for draft in (success, failure, unknown, failure):
        complete(store, draft)
    initial = client.get(path).json()
    assert initial['counts']['review_pending'] == 4 and initial['counts']['ready_to_adopt'] == 3
    assert client.post(path + '/adopt', json={'trace_id': skipped}).status_code == 409
    assert client.post(path + '/adopt', json={'trace_id': ids[2]}).status_code == 409
    assert client.post(path + '/reviews', json={'trace_id': ids[2], 'decision': 'deferred'}).is_success
    for trace_id in ids[:2]:
        response = client.post(path + '/adopt', json={'trace_id': trace_id})
        assert response.is_success and response.json()['decision'] == 'adopted'
        assert client.post(path + '/adopt', json={'trace_id': trace_id}).status_code == 409
        assert client.post(path + '/reviews', json={'trace_id': trace_id, 'decision': 'reset'}).status_code == 409
    edited = {'trace_id': ids[3], 'outcome': 'succeeded', 'analysis': '核对最终出票记录，两张均已交付'}
    assert client.post(path + '/adopt', json={**edited, 'analysis': ' '}).status_code == 422
    assert client.post(path + '/adopt', json={**edited, 'analysis': failure['analysis']}).status_code == 409
    assert client.post(path + '/adopt', json=edited).json()['decision'] == 'modified'
    assert not store.jobs() and preview(client, ids)['included'] == 1
    task = client.get(path).json()
    assert task['counts']['review_pending'] == 0 and task['counts']['adopted'] == 3
    assert task['counts']['modified'] == task['counts']['deferred'] == 1
    assert client.get('/api/tasks?kind=inspection').json()[0]['counts'] == task['counts']
    assert task['items'][2]['current_outcome'] == 'unknown'
    exported = client.get(path + '/export').json()
    assert exported['items'][0]['outcome'] == 'unknown' and 'current_outcome' not in exported['items'][0]
    assert exported['review_history'][-1]['adoption']['analysis'] == edited['analysis']
    assert exported['items'][3]['result'] == initial['items'][3]['result']
    body = {'name': '质检转诊断', 'trace_ids': ids, 'inspection_task_id': task_id, 'start': True}
    assert client.post('/api/tasks', json=body).status_code == 422
    assert client.post('/api/tasks', json={**body, 'trace_ids': [skipped]}).status_code == 409
    response = client.post('/api/tasks', json={**body, 'trace_ids': ids[:2]})
    assert response.status_code == 200, response.text
    linked = client.get(path).json()['items']
    assert all(item['diagnosis_task_id'] == response.json()['task_id'] for item in linked[:2])
    assert all('diagnosis_task_id' not in item for item in linked[2:])
    assert 'diagnosis_task_id' not in client.get(path + '/export').text
    jobs = [store.job(row['job_id'])['business_input'] for row in store.run_rows(response.json()['run_id'])]
    assert jobs[0]['outcome'] == 'succeeded' and jobs[0]['business_analysis'] == success['analysis']
    assert jobs[0]['outcome_deviation'] == ''
    assert jobs[1]['outcome'] == 'failed' and jobs[1]['outcome_deviation'] == failure['analysis']
    assert not jobs[1].get('business_analysis')
    assert edit(client, ids[3], 'succeeded', 'later note').is_success
    assert client.post('/api/tasks', json={**body, 'trace_ids': ids[3:]}).status_code == 409
    assert 'later note' not in client.get(path + '/export').text
    assert client.delete('/api/tasks/' + task_id).is_success
    assert store.trace(ids[1])['data']['outcome_deviation'] == failure['analysis']
    with store.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM inspection_adoptions').fetchone()[0] == 0


def test_conflicts_late_notes_and_known_labels_are_protected(workspace):
    client, store = workspace
    ids = [add(store, name, 'succeeded') for name in ('conflict', 'late', 'busy')]
    ids += [add(store, 'known', 'failed'), add(store, 'insufficient')]
    path = create(client, ids)
    for original, basis in [('succeeded','deviation'), ('succeeded','executed'), ('succeeded','executed'),
                            ('failed','deviation'), ('unknown','uncertain')]:
        complete(store, assess(booking(original), proposal(basis, missing='缺回执' if basis=='uncertain' else '')))
    assert client.get(path).json()['counts']['conflicts'] == 1
    assert client.post(path + '/adopt', json={'trace_id': ids[0]}).status_code == 409
    assert client.post(path + '/adopt', json={'trace_id': ids[0], 'outcome':'failed','analysis':'改判'}).status_code == 409
    assert edit(client, ids[1], 'succeeded', 'human note').is_success
    assert client.post(path + '/adopt', json={'trace_id': ids[1]}).status_code == 409
    assert store.trace(ids[1])['data']['business_analysis'] == 'human note'
    assert client.post('/api/tasks', json={'name': 'busy', 'start': True, 'trace_ids': [ids[2]]}).is_success
    assert client.post(path + '/adopt', json={'trace_id': ids[2]}).status_code == 409
    assert not client.get(path).json()['items'][2]['review']
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(lambda _: client.post(path + '/adopt', json={'trace_id': ids[3]}).status_code, range(2)))
    assert sorted(codes) == [200, 409]
    assert store.trace(ids[3])['data']['outcome_deviation']
    assert client.post(path + '/adopt', json={'trace_id':ids[4], 'outcome':'failed', 'analysis':'经核实没有交付'}).is_success
    assert client.get(path).json()['counts'] == client.get('/api/tasks?kind=inspection').json()[0]['counts']


@pytest.mark.parametrize('valid', [True, False])
async def test_invalid_risk_envelope_is_never_evidence_or_a_clear_result(tmp_path, provider, valid):
    url, calls, state = provider
    def respond(system):
        if valid and 'Inspection-business' in system:
            return proposal()
        return {'untrusted': 'INVALID_PRIVATE_OUTPUT'}
    state['extra_reply'] = respond
    if valid:
        report = await inspect_trace(booking(), settings(tmp_path, url))
        assert report['inspection']['status'] == 'insufficient'
        assert report['inspection']['validation']['risk_unavailable']
        assert report['inspection']['assessment']['outcome'] == 'failed'
        assert not report['inspection']['checks']
        assert len(calls) == 4 and 'INVALID_PRIVATE_OUTPUT' not in str(report)
    else:
        with pytest.raises(ModelError) as exc:
            await inspect_trace(booking(), settings(tmp_path, url))
        assert exc.value.usage['requests'] == len(calls) == 4
    payload = json.loads(calls[-1]['request']['messages'][-1]['content'])
    assert not payload['findings'] and 'INVALID_PRIVATE_OUTPUT' not in str(payload)


@pytest.mark.parametrize('confirmed', [True, False])
async def test_clarification_mismatch_rechecks_instead_of_hiding_a_genuine_interruption(tmp_path, provider, confirmed):
    url, calls, state = provider
    trace = booking()
    trace.messages[-1].content = 'Which session should I book?'
    first = proposal('interrupted')
    second = first if confirmed else proposal('uncertain', scope='needs_input', missing='需要明确场次')
    replies = iter([first, second])

    def respond(system, content):
        if 'Inspection-business' in system:
            return next(replies)
        item = {'basis': 'clarified', 'title': '确认场次', 'reason': '需要明确场次', 'evidence': ['E0.1','E3.1']}
        if 'review' in json.loads(content):
            item['slot'] = 1
        return {'checks': [item]}

    state['extra_request_reply'] = respond
    result = await inspect_trace(trace, settings(tmp_path, url))
    assert result['inspection']['assessment']['outcome'] == ('failed' if confirmed else 'unknown')
    last = json.loads(calls[-1]['request']['messages'][-1]['content'])
    assert last['correction'].startswith('recheck_required_action')
    assert last['findings'][0]['basis'] == 'clarified'


async def test_cross_check_uses_current_replies_and_receipts_without_treating_lexical_matches_as_proof(tmp_path, provider):
    trace = booking()
    trace.messages = [
        Message(step=0, role='user', content='Confirm my seat location and departure time.'),
        Message(step=1, role='tool', content='Departure time 21:35. Seat is 12A.'),
        Message(step=2, role='assistant', content='Your seat is 12A.'),
        Message(step=3, role='assistant', content='The departure time is 21:35.'),
    ]
    url, calls, state = provider

    def respond(system, content):
        if 'Inspection-business' not in system:
            return {'checks':[{'dimension':'delivery', 'verdict':'risk', 'category':'delivery_gap',
                               'reason':'未提及座位', 'title':'座位', 'evidence':['E3.1']}]}
        if 'audit' not in json.loads(content):
            return proposal('deviation', evidence=['E3.1'])
        return proposal('delivered', goal='座位和时间',actual='两次答复分别给出座位和时间',
                        finding='均与记录一致', evidence=['E1.1','E2.1','E3.1'])

    state['extra_request_reply'] = respond
    result = await inspect_trace(trace, settings(tmp_path, url))
    d = result['inspection']['assessment']
    assert d['outcome'] == 'succeeded' and d['reviewed_from'] == 'deviation'
    assert len(calls) == 3
    audit = json.loads(calls[-1]['request']['messages'][-1]['content'])['audit']
    assert audit['earlier_main_output'][0]['id'] == 'E2.1'
    assert audit['possible_support'][0]['receipt']['id'] == 'E1.1'
    assert '21:35' in audit['possible_support'][0]['shared']
    assert '缺少一张' not in d['analysis']


@pytest.mark.parametrize('required_now', [True, False])
async def test_missing_choice_is_checked_against_the_current_deliverable(tmp_path, provider, required_now):
    trace = booking()
    goal = 'Choose an itinerary within my budget.' if required_now else 'List two ways to travel.'
    trace.task_description = goal
    trace.messages = [
        Message(step=0, role='user', content=goal),
        Message(step=1, role='assistant', content='Train or coach. What is your budget?'),
    ]
    url, calls, state = provider
    first = proposal('uncertain', scope='needs_input', goal=goal, actual='Train or coach',
                     finding='No budget specified.', missing='Budget', evidence=['E0.1', 'E1.1'])

    def respond(system, content):
        packet = json.loads(content)
        if 'Inspection-business' not in system:
            item = {'basis': 'satisfied', 'title': 'Travel', 'reason': 'Two options', 'evidence': ['E0.1', 'E1.1']}
            if 'review' in packet:
                item['slot'] = 1
            return {'checks': [item]}
        if 'audit' not in packet or required_now:
            return first
        return {**first, 'scope': 'defined', 'basis': 'delivered', 'finding': 'Both options listed.', 'missing': ''}

    state['extra_request_reply'] = respond
    report = await inspect_trace(trace, settings(tmp_path, url, 'en'))
    decision = report['inspection']['assessment']
    assert decision['outcome'] == ('unknown' if required_now else 'succeeded')
    assert decision['adoptable'] is not required_now
    assert decision['reviewed_from'] == 'uncertain'
    business = [c['request'] for c in calls if 'Inspection-business' in c['request']['messages'][0]['content']]
    assert len(business) == 2
    candidate = json.loads(business[-1]['messages'][-1]['content'])['audit']['candidate']
    assert candidate['scope'] == 'needs_input' and candidate['missing'] == 'Budget'

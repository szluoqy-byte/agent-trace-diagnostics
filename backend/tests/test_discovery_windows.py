"""Small, deterministic gateway scenarios for large-version and long-trace discovery."""

from collections import Counter
import json
from types import SimpleNamespace

import httpx
import pytest
from openai import APIStatusError
from fastapi.testclient import TestClient

from test_discovery import DISCOVER, create, discovery_reply, prepare, release, work
from test_improvement_groups_api import payloads
from test_improvement_tasks import diagnosed, finished
from test_task_improvements import otel_trace
from test_quality import report, sample
from test_raw_discovery import answer, scope
from test_trajdebug import provider
from tracelens.model_runtime.errors import ModelError
from tracelens.workflows.discovery import budget, raw, segments
from tracelens.workflows.discovery.fusion import fuse
from tracelens.workflows.discovery.grouping import discover
from tracelens.workflows.discovery.verification import verify
from tracelens.workflows.issue_model import ImprovementModel


def truncate(response):
    choice, = response['choices']
    choice['finish_reason'] = 'length'
    choice['message']['content'] = '{"partial":"UNTRUSTED_PREFIX"'


def test_gateway_truncation_splits_extraction_grouping_and_anchor_checks(work):
    app, store, calls, state = work
    state['extra_request_reply'] = answer
    truncated = Counter()

    def small_output(response):
        payload, = payloads(calls[-1:])
        for key in ('traces', 'cases', 'checks'):
            if key in payload:
                n = sum(len(c['members']) for c in payload[key]) if key == 'checks' else len(payload[key])
                if n > 2:
                    truncated[key] += 1
                    truncate(response)

    state['override_response'] = small_output
    for n in range(5):
        sample(store, f'query-{n}')
    with TestClient(app) as client:
        job = finished(client, create(client, DISCOVER, scope()))
        assert job['status'] == 'completed', job['results']
        result, = job['results'].values()
        assert result['usage']['requests'] == len(calls)
        assert '_discovery' not in result and 'UNTRUSTED_PREFIX' not in str(job)
        assert set(truncated) == {'traces', 'cases', 'checks'}
        assert all(n <= 2 for n in truncated.values())
        groups = [p for p in payloads(calls) if 'cases' in p and len(p['cases']) <= 2]
        assert len(groups) >= 3 and not groups[0]['existing_groups']
        assert all(p['existing_groups'] for p in groups[1:])
        issue, = report(client)['issues']
        assert issue['count'] == 5
        group, = result['groups']
        assert group['verification']['checked'] == 5
        assert len(set(group['member_ids'])) == 5
        assert all(c['request']['max_tokens'] == 4096 for c in calls)


def long_execution(store, count):
    tid = sample(store, 'long')
    data = store.trace(tid)['data']
    data['messages'] = [dict(step=i, role='user' if i == 0 else 'assistant', content=f'operation {i}')
                        for i in range(count)]
    with store.connect() as db:
        db.execute('UPDATE traces SET data=? WHERE id=?', (json.dumps(data), tid))
    return tid


def test_long_execution_keeps_original_steps_and_resumes_unfinished_segment(work):
    app, store, calls, state = work
    tid = long_execution(store, 1007)
    spans = []
    targets = {317, 812}
    stop = True

    def reply(_, request):
        body = json.loads(request)
        if 'candidates' in body:
            assert {s['step'] for s in body['candidates']} == targets
            return {'keep': ['F2', 'F1']}
        if 'traces' not in body:
            return discovery_reply(body)
        trace, = body['traces']
        span = trace['segment']
        if stop and span['first'] > 300:
            return 'invalid JSON'
        spans.append((span['first'], span['last']))
        findings = []
        for step in trace['steps']:
            if step['step'] in targets:
                text = step['text']
                findings.append(dict(step=step['step'], quote='P1' if isinstance(text, list) else text,
                                     summary=f"fault {step['step']}", category='operation'))
        return {'traces': [{'id': trace['id'], 'findings': findings}]}

    state['extra_request_reply'] = reply
    with TestClient(app) as client:
        preview = client.post(DISCOVER + '/preview', json=scope()).json()
        assert preview['plan']['long_traces'] == 1 and preview['plan']['planned_windows'] == 6
        assert not calls
        path = create(client, DISCOVER, scope())
        failure = finished(client, path)
        assert failure['status'] == 'failed' and '_discovery' not in str(failure['results'])
        assert not report(client)['issues']
        assert len(spans) == 2
        stop = False
        assert client.post(path + '/retry', json={}).is_success
        job = finished(client, path)
        assert job['status'] == 'completed', job['results']
        assert [i for a, b in spans for i in range(a, b + 1)] == list(range(1007))
        agent, = job['snapshot']['agents']
        assert [(s['slot'], s['step']) for s in agent['samples']] == [(1, 317), (2, 812)]
        assert all(s['trace_id'] == tid and s['quote'] == 'operation ' + str(s['step']) for s in agent['samples'])
        assert job['snapshot']['records'][0]['window_count'] == 6
        assert [g['count'] for g in report(client)['issues']] == [1, 1]
        old_count = len(calls)
        assert client.post(DISCOVER, json=prepare(client, DISCOVER, scope())).json()['reused']
        assert len(calls) == old_count
        result, = job['results'].values()
        assert result['usage']['requests'] == old_count


def test_irreducible_length_keeps_checked_work_and_never_publishes_a_partial_group(work):
    app, store, calls, state = work
    state['extra_request_reply'] = answer
    for i in range(3):
        sample(store, f'resume {i}')

    def fail_second_anchor(response):
        payload, = payloads(calls[-1:])
        for check in payload.get('checks', []):
            if check.get('label') and any(m['id'] == 'R3-1' for m in check['members']):
                truncate(response)

    state['override_response'] = fail_second_anchor
    with TestClient(app) as client:
        path = create(client, DISCOVER, scope())
        job = finished(client, path)
        assert job['status'] == 'failed'
        failed, = job['results'].values()
        assert '问题核验' in failed['error'] and '长度上限' in failed['error']
        assert not report(client)['issues']
        assert len(calls) <= 7 and calls[-1]['request']['max_tokens'] == app.state.settings.max_tokens
        cost = len(calls)
        state['override_response'] = lambda _: None
        assert client.post(path + '/retry', json={}).is_success
        done = finished(client, path)
        assert done['status'] == 'completed', done['results']
        retried = payloads(calls[cost:])
        assert all('checks' in p for p in retried)
        labelled = [c for p in retried for c in p['checks'] if c.get('label')]
        assert len(labelled) == 1
        assert [m['id'] for m in labelled[0]['members']] == ['R1-1', 'R3-1']
        assert report(client)['issues'][0]['count'] == 3
        assert next(iter(done['results'].values()))['usage']['requests'] == len(calls)


async def test_fusion_splits_only_between_executions_and_caches_siblings():
    root = dict(source='confirmed', quote='known', summary='known')
    done = {k: {'samples': [dict(root, step=i, quote=f'quote {i}', summary=f'fault {i}') for i in (1, 2)]}
            for k in ('a', 'b', 'c')}
    sizes = []

    async def ask(_, payload, check, stage):
        sizes.append(len(payload['executions']))
        assert all(len(e['candidates']) == 2 for e in payload['executions'])
        if sizes[-1] > 1:
            raise ModelError('truncated', issues=['length'])
        first, second = payload['executions'][0]['candidates']
        return check({'reviews': [dict(id=first['id'], step=1, relation='independent', reason='recorded',
                                        trigger='input', behavior='fault', intervention='check'),
                                  dict(id=second['id'], step=2, relation='repeat', repeat_of=first['id'],
                                       reason='same operation')]})[0]

    model = SimpleNamespace(settings=SimpleNamespace(max_tokens=4096), language='en', ask=ask, usage={},
                            discovery_state={})
    for _ in range(2):
        await fuse(model, dict.fromkeys(done, root), done)
    assert sizes == [3, 1, 1, 1]
    assert all(len(item['samples']) == 1 and item['fusion'][0]['relation'] == 'repeat' for item in done.values())


def test_version_discovery_uses_one_completed_diagnosis_even_with_multiple_tasks(work):
    app, store, calls, state = work
    client = TestClient(app)
    state['extra_request_reply'] = answer
    trace = otel_trace('9' * 32)
    tid, _, _ = diagnosed(client, store, trace, 'OLD_RESULT_NEVER_FORWARD')
    _, newest, _ = diagnosed(client, store, trace, 'LATEST_COMPLETE_ONLY')
    _, failed, _ = diagnosed(client, store, trace, 'FAILED_RESULT_NEVER_FORWARD')
    store.update(failed, status='failed')
    with TestClient(app) as client:
        params = release(include_raw=True)
        row, = client.post(DISCOVER + '/preview', json=params).json()['records']
        assert row['trace_id'] == tid and row['job_id'] == newest and row['using_previous']
        job = finished(client, create(client, DISCOVER, params))
        assert job['status'] == 'completed' and job['available_jobs'] == [newest]
        agent, = job['snapshot']['agents']
        assert agent['count'] == len(agent['raw_sources']) == 1
        requests = payloads(calls)
        record, = [t for p in requests for t in p.get('traces', [])]
        assert record['known_issue']['summary'] == 'LATEST_COMPLETE_ONLY'
        assert 'NEVER_FORWARD' not in str(requests)
        store.add_review(newest, {'decision': 'rejected', 'category': '', 'summary': '已驳回'})
        row, = client.post(DISCOVER + '/preview', json=params).json()['records']
        assert row['source'] == 'raw' and row['job_id'] is None and row['raw_reason'] == 'rejected'


def test_segment_checkpoint_is_private_and_durable_before_completion(work, monkeypatch):
    app, store, calls, state = work
    monkeypatch.setattr(segments, 'STEP_LIMIT', 12)
    monkeypatch.setattr(raw, 'STEP_LIMIT', 12)
    tid = long_execution(store, 36)
    marks = []
    save = store.update_task_improvement

    def record(task_id, results, **options):
        updated = save(task_id, results, **options)
        if options.get('status', 'running') == 'running':
            with store.connect() as db:
                row = db.execute('SELECT results FROM task_improvements WHERE id=?', (task_id,)).fetchone()
                value = next(iter(json.loads(row[0]).values()))
                if '_discovery' in value:
                    marks.append(value)
        return updated

    monkeypatch.setattr(store, 'update_task_improvement', record)
    state['extra_request_reply'] = lambda *_: {'traces': [{'id': 'T1', 'findings': []}]}
    with TestClient(app) as client:
        job = finished(client, create(client, DISCOVER, scope()))
        assert job['status'] == 'completed'
        assert len(calls) == 9 and marks[0]['usage']['requests'] == 8
        assert len(marks[0]['_discovery']['segments'][tid]) == 8
        assert 'operation 2' not in str(marks) and '_discovery' not in str(job['results'])
        assert job['snapshot']['records'][0]['window_count'] == 9


def test_length_inside_one_trace_preserves_step_ownership(work):
    app, store, calls, state = work
    long_execution(store, 10)
    selected = []

    def reply(_, request):
        body = json.loads(request)
        if 'traces' not in body:
            return discovery_reply(body)
        view, = body['traces']
        if 'segment' not in view:
            return {'traces': [{'id': view['id'], 'findings': []}]}
        selected.append(view['segment'])
        # The model sees the same overlap in both windows and tries to report it twice.
        return {'traces': [{'id': view['id'], 'findings': [
            {'step': 4, 'quote': 'operation 4', 'summary': 'late operation', 'category': 'test'}]}]}

    def reject_large(response):
        body, = payloads(calls[-1:])
        if 'traces' in body and 'segment' not in body['traces'][0]:
            truncate(response)

    state.update(extra_request_reply=reply, override_response=reject_large)
    with TestClient(app) as client:
        job = finished(client, create(client, DISCOVER, scope()))
        assert job['status'] == 'completed', job['results']
        assert sum('traces' in p for p in payloads(calls)) == 3
        assert selected == [{'first': 0, 'last': 4}, {'first': 5, 'last': 9}]
        finding, = job['snapshot']['agents'][0]['samples']
        assert finding['step'] == 4 and job['snapshot']['records'][0]['window_count'] == 2


async def test_one_negative_anchor_verdict_prevents_a_large_merge():
    cases = {i: dict(id=i, trace_id=i, step=1, quote='记录', summary='首次偏差',
                     source='raw', source_digest='v1', quote_kind='matched') for i in 'ABCDE'}
    groups = [dict(id='G1', issue_key='key', label='候选', basis='依据', member_ids=list(cases), priority='high')]
    seen, unresolved = [], []

    async def ask(prompt, payload, validate, stage):
        check, = payload['checks']
        ids = [m['id'] for m in check['members']]
        if len(ids) > 2:
            raise budget.overflow(stage, {}, 'context')
        seen.append(ids)
        reply = discovery_reply(payload)
        if ids == ['A', 'E']:
            reply['checks'][0]['members'][0]['role'] = 'related'
        return validate(reply)[0]

    model = SimpleNamespace(settings=SimpleNamespace(max_tokens=4096), language='en', ask=ask, usage={},
                            discovery_state={})
    _, objections = await verify(model, cases, groups, unresolved, [], {})
    assert seen == [['A', i] for i in 'BCDE']
    assert not groups and unresolved == list(cases)
    assert objections[0]['roles']['A'] == 'related'


@pytest.mark.parametrize(('status', 'code', 'splits'), [
    (413, 'request_too_large', True), (400, 'context_length_exceeded', True),
    (422, 'input_too_long', True), (400, 'bad_option', False), (401, 'authentication_error', False)])
async def test_only_explicit_context_errors_split(status, code, splits):
    sizes = []

    async def complete(**params):
        count = len(json.loads(params['messages'][-1]['content'])['cases'])
        sizes.append(count)
        if count > 1:
            response = httpx.Response(status, request=httpx.Request('POST', 'https://example.test'))
            raise APIStatusError('rejected', response=response, body={'code': code})
        choice = SimpleNamespace(finish_reason='stop', message=SimpleNamespace(content='{}'))
        return SimpleNamespace(choices=[choice], usage=None)

    model = ImprovementModel(SimpleNamespace(max_tokens=1024, prompt_language='zh'), complete, {}, 'issue_discovery')
    model.discovery_state = {}

    async def submit(rows):
        await budget.ask(model, 'test', {'cases': rows}, lambda data: (data, []), 'grouping')

    if splits:
        await budget.run(['a', 'b'], submit)
        assert sizes == [2, 1, 1]
    else:
        with pytest.raises(ModelError, match=f'HTTP {status}'):
            await budget.run(['a', 'b'], submit)
        assert sizes == [2]


async def test_one_giant_step_splits_on_input_rejection_and_deduplicates_overlap():
    steps = []
    data = {'messages': [dict(role='tool', step=0, content='left' * 500 + 'double-write' + 'tail' * 500)]}
    source = dict(trace_id='t', ref='R1', title='input', digest=raw.digest(data), pending=True)

    async def ask(prompt, payload, validate, stage):
        assert stage == 'raw_observations'
        view, = payload['traces']
        step, = view['steps']
        steps.append(step['step'])
        if len(step['text']) > 2400:
            raise budget.overflow(stage, {}, 'context')
        assert step['excerpt'] and view['segment']['fragment']
        assert 'double-write' in step['text']
        return validate({'traces': [{'id': view['id'], 'findings': [
            dict(quote='double-write', step=0, summary='unexpected write', category='action')]}]})[0]

    model = SimpleNamespace(language='en', settings=SimpleNamespace(max_tokens=1024),
                            ask=ask, usage={}, discovery_state={})
    done = {}
    await raw.extract(model, [source], lambda _: data, done)
    assert steps == [0, 0, 0] and done['t']['window_count'] == 2
    finding, = done['t']['samples']
    assert finding['step'] == 0 and finding['quote'] in data['messages'][0]['content']
    assert 'fragment_quote' not in finding and done['t']['excerpted']


async def test_cross_segment_selection_shrinks_comparisons_and_keeps_verified_ids():
    sizes = []

    async def ask(prompt, payload, validate, stage):
        assert stage == 'raw_selection'
        items = payload['candidates']
        sizes.append(len(items))
        if len(items) > 4:
            raise budget.overflow(stage, {}, 'context')
        return validate({'keep': [s['id'] for s in items[-3:]]})[0]

    model = SimpleNamespace(language='zh', ask=ask, usage={}, discovery_state={})
    parts = [dict(excerpted=False, samples=[dict(step=i, quote=f'quote {i}', summary='one')]) for i in range(15)]
    for _ in range(2):
        kept = await segments.combine(model, {'ref': 'R3'}, parts, None)
        assert [(s['step'], s['id']) for s in kept['samples']] == [(12, 'R3-1'), (13, 'R3-2'), (14, 'R3-3')]
    assert max(sizes) <= 12 and len(sizes) < 20


def test_diagnosis_supplement_covers_primary_steps_once_and_preserves_sparse_indices():
    messages = [dict(role='user' if i % 49 == 0 else 'tool', content='' if i % 7 == 2 else 'step')
                for i in range(241)]
    parts = list(segments.spans(messages, segments.SUPPLEMENT_STEPS))
    assert len(parts) == 3 and all(len(indices) <= 96 for indices, _ in parts)
    covered = [i for indices, span in parts for i in indices if segments.owns({'segment': span}, i)]
    assert covered == [i for i, message in enumerate(messages) if message['content']]


async def test_rejected_single_case_catalog_is_ranked_again_and_only_seen_ids_are_recorded():
    labels = ['lookup failure', 'stale session', 'missing field', 'duration conversion']
    history = [dict(id=f'H{i}', issue_key=f'issue-{i}', label=label) for i, label in enumerate(labels)]
    cases = {'D': dict(id='D', step=1, quote='45 seconds', summary=labels[-1], source='confirmed')}
    sizes, tested = [], {}

    async def ask(_, payload, validate, stage):
        candidates = payload['existing_groups']
        sizes.append(len(candidates))
        if len(candidates) > 1:
            raise budget.overflow(stage, {}, 'context')
        assert candidates[0]['id'] == 'H3'
        reply = {'groups': [dict(group_id='H3', basis='same units', member_ids=['D'], priority='high')],
                 'unassigned_ids': []}
        data, issues = validate(reply)
        assert not issues
        return data

    model = SimpleNamespace(language='en', settings=SimpleNamespace(max_tokens=4096),
                            ask=ask, usage={}, discovery_state={})
    groups, unresolved, failed, error = await discover(model, 'agent', cases, {}, history=history, tested=tested,
                                                        rules='use evidence')
    assert sizes == [4, 2, 1] and not (unresolved or failed or error)
    assert groups[0]['issue_key'] == 'issue-3' and tested['D'] == ['issue-3']

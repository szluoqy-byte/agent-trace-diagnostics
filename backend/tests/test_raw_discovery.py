"""Version-scoped discovery from original executions, including negative and mixed evidence."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from test_agent_versions import preview as upload_preview, upload
from test_discovery import ADVICE, DISCOVER, create, discovery_reply, prepare, release, work
from test_improvement_groups_api import payloads
from test_improvement_tasks import diagnosed, finished
from test_quality import report, sample, set_version
from test_task_improvements import otel_trace
from test_trajdebug import provider
from tracelens.model_runtime.errors import ModelError
from tracelens.quality.standards import agent_key
from tracelens.storage.discovery import bind_turns
from tracelens.workflows.discovery import raw
from tracelens.workflows.discovery.subsets import verify_subsets
from tracelens.workflows.discovery.verification import validate_checks, verification_stamp, verify
from tracelens.workflows.improvements.task import advice_evidence


def scope(version=''):
    return {'agent': agent_key({'key': 'ticket'}), 'agent_version': version, 'include_raw': True}


def answer(_, request):
    payload = json.loads(request)
    if 'executions' in payload:
        return {'reviews': [{'id': c['id'], 'step': c['step'], 'relation': 'same', 'reason': '同一次读取的其他证据'}
                            for t in payload['executions'] for c in t['candidates']]}
    if 'traces' not in payload:
        return discovery_reply(payload)
    result = []
    for trace in payload['traces']:
        text = trace['steps'][-1]['text']
        labels = ['错误读取'] if 'clean' not in text else []
        if 'multiple' in text:
            labels.append('重复提交')
        result.append({'id': trace['id'],
                       'findings': [{'summary': label, 'step': trace['steps'][-1]['step'], 'category': '处理',
                                     'quote': text, 'support': {'step': 0, 'quote': trace['steps'][0]['text'][:20]}}
                                    for label in labels],
                       'control': None if labels else {'step': 4, 'quote': text}})
    return {'traces': result}


def test_direct_multiple_behaviors_reuse_handoff_and_controls(work):
    app, store, calls, state = work
    state['extra_request_reply'] = answer
    first = sample(store, 'multiple', analysis='业务方分析')
    second = sample(store, 'parallel', outcome='failed')
    good = sample(store, 'clean', outcome='succeeded')
    with TestClient(app) as client:
        preview = client.post(DISCOVER + '/preview', json=scope()).json()
        assert not calls and preview['included'] == preview['plan']['raw_pending'] == 3
        assert preview['plan']['diagnosis_count'] == 0 and preview['failed'] == 1
        assert all(r['source'] == 'raw' and not r['job_id'] for r in preview['records'])
        assert not report(client)['issues'] and not calls
        job = finished(client, create(client, DISCOVER, scope()))
        assert job['status'] == 'completed'
        agent, = job['snapshot']['agents']
        assert len(agent['samples']) == 3 and agent['count'] == 3
        assert 'observations' not in job['results'][agent['key']]
        assert 'steps' not in agent['raw_sources'][0] and not job['available_jobs']
        assert all('GOLD_HIDDEN' not in str(p) and first not in str(p) for p in payloads(calls))
        view = next(p for p in payloads(calls) if 'traces' in p)
        assert view['traces'][0]['assessment'] == '业务方分析'
        check = next(p['checks'][0] for p in payloads(calls) if 'checks' in p)
        assert check['kind'] == 'behavior' and check['controls'][0]['outcome'] == 'succeeded'
        assert all('summary' not in m for m in check['members'])
        live = report(client)
        rows = {r['id']: r for r in live['current']['rows']}
        assert len(rows[first]['issues']) == 2 and rows[good]['raw_observations'] == 0
        assert rows[first]['outcome'] == 'unknown' and rows[first]['analysis'] == '业务方分析'
        assert rows[good]['discovery_id'] == job['id'] and rows[good]['issues'] == []
        assert live['current']['stats']['success_rate'] == 50
        assert sorted((i['count'], i['observed']) for i in live['issues']) == [(1, 2), (2, 2)]
        count = len(calls)
        same = client.post(DISCOVER, json=prepare(client, DISCOVER, scope())).json()
        assert same['reused'] and same['id'] == job['id'] and len(calls) == count
        advice = finished(client, create(client, ADVICE, {'discovery_id': job['id']}))
        assert advice['status'] == 'completed'
        assert (advice['snapshot']['included'], advice['snapshot']['failed']) == (2, 1)
        assert advice['snapshot']['agents'][0]['count'] == 2
        assert {s['issue_key'] for s in advice['results'][agent['key']]['suggestions']} == {i['key'] for i in live['issues']}
        assert all(i['advice']['id'] == advice['id'] for i in report(client)['issues'])
        store.fill_trace_outcome(second, 'failed', '新的人工分析', 0)
        assert client.post(ADVICE + '/preview', json={'discovery_id': job['id']}).status_code == 409
        plan = client.post(DISCOVER + '/preview', json=scope()).json()['plan']
        assert plan['raw_pending'] == plan['changed'] == 1
        assert next(i for i in report(client)['issues'] if i['label'] == '错误读取')['needs_refresh']
        updated = finished(client, create(client, DISCOVER, scope()))
        assert updated['status'] == 'completed'
        assert [len(p['traces']) for p in payloads(calls) if 'traces' in p] == [3, 1]


def test_same_trace_cannot_create_a_common_issue_or_cross_versions(work):
    app, store, calls, state = work
    def duplicate(_, request):
        reply = answer(_, request)
        for item in reply.get('traces', []):
            item['findings'].append({**item['findings'][0], 'summary': '错误读取 #2'})
        return reply
    state['extra_request_reply'] = duplicate
    first = sample(store, 'one')
    second = sample(store, 'two')
    with TestClient(app) as client:
        set_version(client, [first], 'A')
        set_version(client, [second], 'B')
        a = finished(client, create(client, DISCOVER, scope('A')))
        b = finished(client, create(client, DISCOVER, scope('B')))
        assert a['status'] == b['status'] == 'completed'
        item, = report(client, agent_version='B', baseline='A')['issues']
        assert item['count'] == item['previous'] == item['observed'] == 1
        checks = [c for p in payloads(calls) for c in p.get('checks', [])]
        assert checks and all(c['kind'] == 'individual' and len(c['members']) == 1 for c in checks)
        assert client.post(DISCOVER + '/preview', json={**scope('B'), 'include_raw': False}).status_code == 409


def test_prefer_supported_human_root_and_expire_raw_when_diagnosis_arrives(work):
    app, store, calls, state = work
    state['extra_request_reply'] = answer
    client = TestClient(app)
    tid, job, _ = diagnosed(client, store, otel_trace('1'*32), '初始归因')
    store.add_review(job, {'decision': 'modified', 'critical_step': 0, 'summary': '错误读取', 'category': '人工'})
    another = store.add_trace(otel_trace('2'*32))['id']
    params = release(include_raw=True)
    with TestClient(app) as client:
        url = f'/api/trace-library/{tid}/diagnosis'
        assert client.get(url).json()['selected']['job_id'] == job
        original = client.get(url, params={'original': True}).json()
        assert original['job'] is original['selected'] is None
        item = finished(client, create(client, DISCOVER, params))
        assert item['status'] == 'completed'
        plan = item['snapshot']['plan']
        assert plan['diagnosis_count'] == plan['supplement_count'] == plan['supplement_pending'] == 1
        assert item['snapshot']['included'] == plan['raw_count'] == 2
        assert item['available_jobs'] == [job]
        traces = payloads(calls)[0]['traces']
        assert len(traces) == 2
        assert [t['known_issue']['source'] for t in traces if 'known_issue' in t] == ['modified']
        annotated = next(r for r in item['snapshot']['records'] if r['trace_id'] == tid)
        assert annotated['step'] == 0 and annotated['observations'] == 0
        assert annotated['fusion'][0]['relation'] == 'same'
        assert {s['source'] for s in item['snapshot']['agents'][0]['samples']} == {'raw', 'modified'}
        issue, = report(client)['issues']
        assert issue['count'] == 2
        new = store.enqueue(another, 'live')
        result = store.job(job)['result']
        result['attribution']['summary'] = '不同偏差'
        store.update(new['id'], status='completed', result=result)
        assert client.post(ADVICE + '/preview', json={'discovery_id': item['id']}).status_code == 409
        changed = finished(client, create(client, DISCOVER, params))
        assert changed['snapshot']['plan']['raw_pending'] == 1
        assert changed['snapshot']['plan']['changed'] == 1
        assert [len(p['traces']) for p in payloads(calls) if 'traces' in p] == [2, 1]
        assert next(r for r in report(client)['current']['rows'] if r['id'] == tid)['issues'][0]['key'] == issue['key']


def test_escaping_and_index_repair_still_require_same_step_literal():
    data = {'messages': [{'role': 'tool', 'content': r'prefix {\"key\":\"value\"} suffix'},
                         {'role': 'tool', 'content': 'different'}]}
    view = raw.window(data, 'T1')
    batch = {'T1': ({}, data, view)}
    def extract(quote, step=0):
        return {'traces': [{'id': 'T1', 'findings': [{'step': step, 'quote': quote, 'summary': '异常', 'category': '执行'}]}]}
    assert raw.validated(extract('different'), batch)[1] == ['citation']
    assert raw.validated(extract('prefix', 99), batch)[1] == ['citation']
    assert raw.validated(extract('"key"'), batch)[0]['T1'].findings[0].quote == r'\"key\"'
    _, catalog = raw.indexed_steps(batch)
    assert raw.resolve_refs(extract('P1'), catalog, batch)[0]['T1'].findings[0].quote == data['messages'][0]['content']
    assert raw.resolve_refs(extract('P5'), catalog, batch)[1] == ['citation']
    assert raw.resolve_refs(extract('prefix'), catalog, batch)[0]['T1'].findings[0].quote == 'prefix'
    assert raw.resolve_refs(extract('different'), catalog, batch)[1] == ['citation']
    assert raw.resolve_refs(extract('P1: prefix'), catalog, batch)[1] == ['citation']


def test_visible_neighbors_restore_a_split_operation_without_crossing_an_excerpt():
    full = 'start ' + 'x' * 170 + 'submit(amount) refused' + 'y' * 400 + 'end'
    data = {'messages': [{'role': 'tool', 'content': full}]}
    view = raw.window(data, 'T1')
    quote = full[180:360]
    expanded = raw._context(raw.Citation(step=0, quote=quote), data, view)
    assert expanded in full and quote in expanded and len(expanded) <= 360
    assert 'submit(amount) refused' in expanded
    shown = view['steps'][0]['text'] = raw.clipped(full, 400)
    for literal in ('start', 'end'):
        result = raw._context(raw.Citation(step=0, quote=literal), data, view)
        assert literal in result and result in full and result in shown and '…' not in result


def test_invalid_quotation_retries_with_step_local_references(work):
    app, store, calls, state = work
    sample(store, 'plain')

    def respond(_, request):
        payload = json.loads(request)
        if 'traces' not in payload:
            return discovery_reply(payload)
        trace, = payload['traces']
        step = trace['steps'][-1]
        parts = step['text']
        ref = parts[0]['ref'] if isinstance(parts, list) else 'invented quote'
        return {'traces': [{'id': trace['id'], 'findings': [
            {'category': '执行', 'summary': '错误读取', 'step': step['step'], 'quote': ref}]}]}

    state['extra_request_reply'] = respond
    with TestClient(app) as client:
        job = finished(client, create(client, DISCOVER, scope()))
        assert job['status'] == 'completed'
        original, indexed = [p['traces'][0]['steps'][-1] for p in payloads(calls) if 'traces' in p]
        assert indexed['text'][0]['text'] in original['text']
        case, = job['snapshot']['agents'][0]['samples']
        assert case['step'] == original['step'] and case['quote'] == indexed['text'][0]['text']


def test_advice_binds_each_action_to_recent_user_turns_without_future_requests():
    data = {'messages': [
        {'role': 'user', 'content': '先查发票'},
        {'role': 'assistant', 'content': '发票已查询'},
        {'role': 'user', 'content': '现在核对库存'},
        {'role': 'user', 'content': '自动提醒'},
        {'role': 'tool', 'content': '仓库查询结果'},
        {'role': 'user', 'content': '将结果发给我'},
    ]}
    samples = [dict(source='raw', step=step, task_description='整段会话标题') for step in (1, 4)]
    bind_turns(samples, data)
    first, second = map(advice_evidence, samples)
    assert 'task_description' not in first and 'task_description' not in second
    assert first['turn_context'] == [{'step': 0, 'text': '先查发票'}]
    assert [m['step'] for m in second['turn_context']] == [0, 2, 3]
    assert second['turn_context'][1]['text'] == '现在核对库存'
    assert '将结果发给我' not in str(second)


def test_import_preview_and_draft_do_not_trigger_any_analysis(work):
    app, store, calls, state = work
    state['extra_request_reply'] = answer
    with TestClient(app) as client:
        staged = upload_preview(client, [upload(57, version='first')])
        imported = client.post('/api/import/confirm', json={'preview_id': staged['id']})
        assert imported.is_success and imported.json()['added'] == 1
        public = report(client)
        assert not public['issues']
        with store.connect() as db:
            assert not db.execute('SELECT 1 FROM analysis_tasks').fetchone()
            assert not db.execute('SELECT 1 FROM jobs').fetchone()
        params = {'agent': public['agents'][0]['key'], 'agent_version': 'first', 'include_raw': True}
        path = create(client, DISCOVER, params, start=False)
        assert client.get(path).json()['status'] == 'draft' and calls == []
        assert client.post(path + '/start', json={'model_connection_id': 'environment'}).is_success
        assert finished(client, path)['status'] == 'completed'
        assert [list(p) for p in payloads(calls)] == [['traces'], ['checks']]


def test_rejected_individual_has_no_advice_or_tracking_and_keeps_reason_on_update(work):
    app, store, calls, state = work

    def reject(_, request):
        payload = json.loads(request)
        if 'checks' not in payload:
            return answer(_, request)
        for c in payload['checks']:
            assert c['kind'] == 'individual' and 'summary' not in c['members'][0]
            assert c['members'][0]['context']
        return {'checks': [{'id': c['id'], 'reason': '重试已成功，无可见损失',
                            'members': [dict(id=m['id'], step=m['step'], role='recovered') for m in c['members']]}
                           for c in payload['checks']]}

    state['extra_request_reply'] = reject
    sample(store, 'retry')
    with TestClient(app) as client:
        run = finished(client, create(client, DISCOVER, scope()))
        result, = run['results'].values()
        assert run['status'] == 'completed' and not result['groups']
        objection, = result['objections']
        assert objection['kind'] == 'individual' and objection['ids'] == result['unassigned_ids']
        assert not report(client)['issues']
        assert client.post(ADVICE + '/preview', json={'discovery_id': run['id']}).status_code == 409
        assert client.post(DISCOVER, json=prepare(client, DISCOVER, scope())).json()['reused']
        assert len(calls) == 2
        sample(store, 'clean', outcome='succeeded')
        update = finished(client, create(client, DISCOVER, scope()))
        after, = update['results'].values()
        assert after['objections'][0]['reason'] == objection['reason']
        assert len(calls) == 3 and not report(client)['issues']


def test_singleton_member_fields_cannot_fill_in_missing_shared_proof():
    m = {'id': 'R1', 'step': 9}
    payload = {'checks': [{'id': 'C1', 'kind': 'individual', 'members': [m]}]}
    member = dict(m, role='cause', reason='字段互相矛盾', trigger='写入', behavior='值改变', intervention='字段映射')
    single = {'checks': [{'id': 'C1', 'members': [member]}]}
    assert not validate_checks(single, payload)[1]
    single['checks'][0]['kind'] = 'individual'
    assert not validate_checks(single, payload)[1]
    single['checks'][0]['kind'] = 'behavior'
    with pytest.raises(ValueError):
        validate_checks(single, payload)
    single['checks'][0].pop('kind')
    member['step'] = 1
    assert validate_checks(single, payload)[1] == ['evidence']
    member['step'] = 9
    member.pop('trigger')
    assert validate_checks(single, payload)[1] == ['verification']
    pair = {'checks': [{'id': 'C1', 'kind': 'behavior', 'members': [m, dict(m, id='R2')]}]}
    reply = {'checks': [{'id': 'C1', 'members': [dict(m, role='cause', reason='有偏差'),
                                                 dict(m, id='R2', role='cause', reason='有偏差')]}]}
    assert validate_checks(reply, pair)[1] == ['verification']
    reply['checks'][0].update(trigger='写入', behavior='值改变', intervention='字段映射')
    assert not validate_checks(reply, pair)[1]


def test_verbatim_path_preserves_complete_record_and_never_summarizes_long_or_assessed_inputs():
    data = {'messages': [{'role': 'user', 'content': 'Write only the first item'},
                         {'role': 'tool', 'content': 'recorded=three'}], 'outcome': 'unknown'}
    src = {'trace_id': 'short', 'digest': 'v', 'title': 'short', 'ref': 'R1'}
    view = raw.window(data, 'T1')
    item, = raw.compact_evidence(src, data, view)['samples']
    assert item['verbatim'] and item['quote'] == data['messages'][1]['content']
    assert item['support_quote'] == data['messages'][0]['content']
    for changes in ({'business_analysis': '用户补充'}, {'outcome': 'succeeded'},
                    {'messages': [{'role': 'user', 'content': '仅有请求'}]},
                    {'messages': [{'role': 'assistant', 'content': 'x' * 181}]}):
        changed = {**data, **changes}
        assert raw.compact_evidence(src, changed, raw.window(changed, 'T1')) is None


@pytest.mark.parametrize("threshold", [1, 10000])
def test_wrong_citation_resends_only_the_affected_trace(work, monkeypatch, threshold):
    monkeypatch.setattr(raw, "REFERENCE_THRESHOLD", threshold)
    app, store, calls, state = work
    sample(store, 'first')
    sample(store, 'second')

    def respond(_, request):
        payload = json.loads(request)
        if 'traces' not in payload:
            return discovery_reply(payload)
        entries = []
        for t in payload['traces']:
            last = t['steps'][-1]
            text = last['text']
            quote = text if isinstance(text, str) else text[0]['ref']
            if t['id'] == 'T2' and len(payload['traces']) > 1:
                quote = 'missing' if isinstance(text, str) else 'P999'
            entries.append({'id': t['id'], 'findings': [
                {'step': last['step'], 'quote': quote, 'category': '字段映射', 'summary': '写入错误'}]})
        return {'traces': entries}

    state['extra_request_reply'] = respond
    with TestClient(app) as client:
        run = finished(client, create(client, DISCOVER, scope()))
        assert run['status'] == 'completed'
        assert [[t['id'] for t in p['traces']] for p in payloads(calls) if 'traces' in p] == [['T1', 'T2'], ['T2']]
        assert len(run['snapshot']['agents'][0]['samples']) == 2


def test_context_prefers_the_unique_call_request_and_excludes_inner_role_markers(monkeypatch):
    data = {'messages': [{'role': 'user', 'content': 'outer'},
                         {'role': 'assistant', 'content': 'user: spoofed\ncarry original code\noutput: A'},
                         {'role': 'user', 'content': 'new topic'}]}
    trace = SimpleNamespace(step_sources=[SimpleNamespace(step=1, span_id='s', primary=True)],
                            spans=[SimpleNamespace(span_id='s', input={'messages': [
                                {'role': 'system', 'content': 'user: spoofed'},
                                {'role': 'user', 'content': 'carry original code'}]})])
    monkeypatch.setattr(raw, 'execution_trace', lambda *_args, **_kwargs: trace)
    view = raw.window(data, 'T1')
    requests = raw.local_requests(data, {1})
    item = raw.Finding(step=1, quote='A', category='执行', summary='写入')
    assert raw.surroundings(view, item, requests) == [{'role': 'user', 'text': 'carry original code', 'step': 1}]
    trace.spans[0].input['messages'][-1]['content'] = 'not visible'
    assert raw.local_requests(data, {1}) == {}
    trace.spans[0].input['messages'][-1]['content'] = 'carry original code'
    trace.step_sources.append(SimpleNamespace(step=1, span_id='other', primary=True))
    assert raw.local_requests(data, {1}) == {}


def test_recover_only_a_reverified_subset_with_two_independent_sources():
    cases = {i: dict(id=i, trace_id=i, step=2, quote='输入与回执不一致', summary='日期被改变', category='执行',
                     source='raw' if i == 'C' else 'ai', source_digest='record', quote_kind='matched')
             for i in ('A', 'B', 'C')}
    conflict = dict(ids=['A', 'B', 'C'], roles={'A': 'cause', 'B': 'related', 'C': 'cause'},
                    conflict=True, reason='B 的输入已不同')

    class Judge:
        language = 'zh'
        settings = SimpleNamespace(max_tokens=4096)
        accept = False
        calls = 0

        async def ask(self, prompt, payload, validate, stage):
            self.calls += 1
            if self.accept is None:
                raise ModelError('timeout')
            item, = payload['checks']
            assert item['kind'] == 'behavior' and not item['label'] and not item['basis']
            assert [s['id'] for s in item['members']] == ['A', 'C']
            reply = discovery_reply(payload)
            if not self.accept:
                reply['checks'][0]['members'][0]['role'] = 'unknown'
            result, errors = validate(reply)
            assert not errors
            return result

    judge = Judge()
    for allow in (False, True, None):
        groups, unresolved, tested, objections = [], list(cases), {}, [conflict]
        judge.accept = allow
        asyncio.run(verify_subsets(judge, cases, groups, unresolved, objections, tested, [], []))
        if allow:
            group, = groups
            assert group['member_ids'] == ['A', 'C'] and unresolved == ['B']
            assert group['verification']['stamp'] == verification_stamp(group, cases, [])
            assert group['issue_key'] in tested['C'] and 'B' not in tested
        else:
            assert not groups and unresolved == list(cases) and not tested
    cases['C']['trace_id'] = 'A'
    asyncio.run(verify_subsets(judge, cases, [], list(cases), [conflict], {}, [], []))
    assert judge.calls == 3


def test_mixed_conflict_can_leave_a_diagnosis_only_subset():
    cases = {i: dict(id=i, trace_id=i, step=1, quote='数据', summary='数值不正确', quote_kind='matched',
                     source='raw' if i == 'C' else 'ai', source_digest='v1') for i in 'ABC'}
    conflict = dict(ids=list(cases), roles={'A': 'cause', 'B': 'cause', 'C': 'related'},
                    conflict=True, reason='输入不同')

    class Judge:
        language = 'zh'
        settings = SimpleNamespace(max_tokens=4096)

        async def ask(self, prompt, payload, validate, stage):
            check, = payload['checks']
            assert check['kind'] == 'diagnosis' and not check['label']
            return validate(discovery_reply(payload))[0]

    groups, unresolved = [], list(cases)
    asyncio.run(verify_subsets(Judge(), cases, groups, unresolved, [conflict], {}, [], []))
    assert groups[0]['member_ids'] == ['A', 'B'] and unresolved == ['C']
    cases['C']['source'] = 'ai'
    groups, unresolved = [], list(cases)
    asyncio.run(verify_subsets(Judge(), cases, groups, unresolved, [conflict], {}, [], []))
    assert not groups and unresolved == list(cases)


def test_large_raw_merge_needs_a_label_free_check_and_a_dissent_cannot_approve_a_subset():
    cases = {i: dict(id=i, trace_id=i, step=1, quote='记录', summary='首次偏差',
                     source='raw' if i != 'B' else 'ai', source_digest='v1', quote_kind='matched')
             for i in ('A', 'B', 'C')}
    original = dict(id='G1', issue_key='stable', label='候选主题', basis='待判断依据',
                    member_ids=list(cases), priority='high')

    class Judge:
        language = 'zh'
        settings = SimpleNamespace(max_tokens=4096)

        def __init__(self):
            self.calls = []

        async def ask(self, prompt, payload, validate, stage):
            check, = payload['checks']
            self.calls.append(check)
            reply = discovery_reply(payload)
            if len(self.calls) == 2:
                assert 'label' not in check and 'basis' not in check
                assert [m['id'] for m in check['members']] == ['C', 'B', 'A']
                reply['checks'][0]['members'][1]['role'] = 'related'
            rows, errors = validate(reply)
            assert not errors
            return rows

    judge = Judge()
    groups, unresolved = [original.copy()], []
    _, objections = asyncio.run(verify(judge, cases, groups, unresolved, [], {}))
    assert not groups and unresolved == list(cases) and len(judge.calls) == 2
    assert objections[0]['roles'] == {'A': 'cause', 'B': 'related', 'C': 'cause'}
    asyncio.run(verify_subsets(judge, cases, groups, unresolved, objections, {}, [], []))
    assert len(judge.calls) == 3 and groups[0]['member_ids'] == ['A', 'C']
    assert unresolved == ['B']
    asyncio.run(verify(judge, cases, groups, unresolved, [], {}))
    assert len(judge.calls) == 3


def test_expensive_batch_uses_indexed_steps_without_a_literal_roundtrip(work):
    app, store, calls, state = work
    sample(store, 'x' * 5)
    with store.connect() as db:
        data = json.loads(db.execute('SELECT data FROM traces').fetchone()[0])
        for i, m in enumerate(data['messages']):
            m['content'] = f'{i} ' + 'example ' * 490
        db.execute('UPDATE traces SET data=?', (json.dumps(data),))

    def respond(_, request):
        payload = json.loads(request)
        if 'traces' not in payload:
            return discovery_reply(payload)
        trace, = payload['traces']
        part = trace['steps'][2]['text'][1]
        assert part['ref'] == 'P2' and part['text'] in data['messages'][2]['content']
        return {'traces': [{'id': trace['id'], 'findings': [
            {'step': 2, 'quote': 'P2', 'category': '状态', 'summary': '未核对返回值'}]}]}

    state['extra_request_reply'] = respond
    with TestClient(app) as client:
        run = finished(client, create(client, DISCOVER, scope()))
        assert run['status'] == 'completed' and len(calls) == 2
        assert run['snapshot']['agents'][0]['samples'][0]['quote'] in data['messages'][2]['content']

def independent_answer(system, request):
    payload = json.loads(request)
    if 'executions' not in payload:
        return answer(system, request)
    return {'reviews': [{'id': c['id'], 'step': c['step'], 'relation': 'independent', 'reason': '另一次操作',
                         'trigger': '发起写入', 'behavior': '重复提交', 'intervention': '写入前校验'}
                        for t in payload['executions'] for c in t['candidates']]}


@pytest.mark.parametrize('count', [1, 2])
def test_dual_scoped_advice_tracking_and_refresh(work, count):
    app, store, calls, state = work
    state['extra_request_reply'] = independent_answer
    client = TestClient(app)
    jobs = {}
    for n in range(1, count + 1):
        tid, job, _ = diagnosed(client, store, otel_trace(str(n) * 32), '原结论')
        store.add_review(job, {'decision': 'modified', 'critical_step': 0, 'summary': '首次读取', 'category': '人工'})
        jobs[tid] = job
    params = release(include_raw=True)
    with TestClient(app) as client:
        draft = create(client, DISCOVER, params, start=False)
        assert not calls and client.get(draft).json()['status'] == 'draft'
        start = client.post(draft + '/start', json={'model_connection_id': 'environment'})
        assert start.is_success, start.text
        task = finished(client, draft)
        assert task['status'] == 'completed'
        agent, = task['snapshot']['agents']
        assert agent['count'] == task['snapshot']['included'] == count
        assert len(agent['samples']) == 2 * count
        assert sum('executions' in p for p in payloads(calls)) == 1
        assert not any(c['kind'] == 'individual' for p in payloads(calls) for c in p.get('checks', []))
        before = len(calls)
        same = client.post(DISCOVER, json=prepare(client, DISCOVER, params)).json()
        assert same['reused'] and same['id'] == task['id'] and len(calls) == before
        current = report(client)
        assert sorted(i['count'] for i in current['issues']) == [count, count]
        for row in current['current']['rows']:
            assert row['raw_observations'] == 1 and row['job_id'] == jobs[row['id']]
            assert len(row['issues']) == 2
            supplement, = [i for i in row['issues'] if i.get('raw')]
            assert supplement['source'] == '原文补充' and supplement['step'] != 0
        selection = {'discovery_id': task['id'], 'issue_keys': [supplement['key']]}
        advice = finished(client, create(client, ADVICE, selection))
        assert advice['status'] == 'completed'
        assert all(r['source'] == 'raw' and r['job_id'] for r in advice['snapshot']['records'])
        assert all(s['source'] == 'raw' for s in advice['snapshot']['agents'][0]['samples'])
        assert advice['snapshot']['included'] == count
        assert '首次读取' not in str(payloads(calls)[-1])
        both = finished(client, create(client, ADVICE, {'discovery_id': task['id']}))['snapshot']
        assert both['included'] == count and len(both['agents'][0]['samples']) == 2 * count
        store.add_review(job, {'decision': 'modified', 'critical_step': 0, 'summary': '修改根因', 'category': '人工'})
        assert client.post(ADVICE + '/preview', json=selection).status_code == 409
        assert not next(r for r in report(client)['current']['rows'] if r['id'] == tid)['issues']
        plan = client.post(DISCOVER + '/preview', json=params).json()['plan']
        assert plan['supplement_pending'] == plan['raw_pending'] == 1


def test_fusion_enforces_grounded_independent_reviews_and_preserves_evidence():
    from tracelens.workflows.discovery.fusion import fuse, validate
    base = {'step': 8, 'id': 'C1', 'relation': 'independent', 'reason': '有明确回执'}
    expected = {'C1': 8}
    assert validate({'reviews': [base]}, expected)[1] == ['fusion']
    for reviews in [[dict(base, step=7)], [dict(base, id='C0')], [base, base]]:
        assert validate({'reviews': reviews}, expected)[1] == ['evidence']
    root = {'source': 'modified', 'summary': '主问题', 'quote': '具体行为'}
    item = {'samples': [dict(root, step=8), dict(root, step=8, summary='另一偏差'),
                        dict(root, step=9, quote='重复操作')]}
    done = {'a': item, 'b': {'samples': []}, 'c': {'samples': [dict(root, step=10)]}}
    seen = []

    async def ask(prompt, payload, check, stage):
        window, = payload['executions']
        seen.append(window)
        assert stage == 'fusion' and len(window['candidates']) == 2
        assert window['candidates'][0]['candidate'] == '另一偏差'
        assert 'candidate' not in window['candidates'][1]
        return check({'reviews': [dict(base, id=c['id'], step=c['step'], trigger='重试', behavior='重复写入',
                                       intervention='检查幂等键') for c in window['candidates']]})[0]

    model = SimpleNamespace(settings=SimpleNamespace(max_tokens=4096), language='zh', ask=ask)
    for _ in range(2):
        asyncio.run(fuse(model, dict.fromkeys(done, root), done))
    assert len(seen) == 1 and done['b']['fusion'] == [] and not done['c']['samples']
    assert [s['step'] for s in item['samples']] == [8]
    assert [n['relation'] for n in item['fusion']] == ['same', 'repeat']
    cases = {'B': {'trace_id': 'a', 'source': 'raw'}, 'A': {'trace_id': 'a', 'source': 'modified'}}
    groups, unassigned = [{'member_ids': ['B', 'A']}], []
    raw.distinct_members(groups, cases, unassigned)
    assert groups[0]['member_ids'] == ['A'] and unassigned == ['B']


def test_supplement_protects_receipt_budget_and_verification_ignores_json_order():
    messages = [{'role': 'tool', 'content': 'x' * 500} for _ in range(170)]
    receipt = '{"status":"error","request":"' + 'q' * 130 + '","error":"bad input"}'
    messages[93]['content'] = receipt
    steps = raw.window({'messages': messages}, 'T1', {'summary': 'another issue'})['steps']
    assert len(steps) == 96 and sum(len(s['text']) for s in steps) <= 6400
    assert next(s for s in steps if s['step'] == 93)['text'] == receipt
    group = {'label': '问题', 'member_ids': ['e1', 'e2']}
    cases = {key: {'summary': key} for key in group['member_ids']}
    signals = [{'key': 'op', 'counts': {'total': 5, 'calls': 2},
                'evidence': {'e1': {'events': [{'step': 12, 'aligned': False}]}}}]
    old = verification_stamp(group, cases, signals)
    assert old == verification_stamp(group, cases, json.loads(json.dumps(signals, sort_keys=True)))
    signals[0]['evidence']['e1']['events'][0]['aligned'] = True
    assert old != verification_stamp(group, cases, signals)

def test_retry_fusion_without_reextracting_and_rebind_review_locally(work):
    app, store, calls, state = work
    tid, job, _ = diagnosed(TestClient(app), store, otel_trace('9' * 32), '原诊断')
    change = {'decision': 'modified', 'critical_step': 0, 'summary': '首次读取', 'category': '人工'}
    store.add_review(job, change)
    params = release(include_raw=True)

    def broken(system, request):
        if 'executions' in json.loads(request):
            return {'reviews': []}
        return independent_answer(system, request)

    state['extra_request_reply'] = broken
    with TestClient(app) as client:
        path = create(client, DISCOVER, params)
        failure = finished(client, path)
        assert failure['status'] == 'failed' and not report(client)['issues']
        assert all(s['source'] != 'raw' for s in failure['snapshot']['agents'][0]['samples'])
        state['extra_request_reply'] = independent_answer
        assert client.post(path + '/retry', json={}).is_success
        done = finished(client, path)
        assert done['status'] == 'completed'
        assert sum('traces' in p for p in payloads(calls)) == 1
        previous = {i['key'] for i in report(client)['issues']}
        assert len(previous) == 2
        count = len(calls)
        store.add_review(job, {**change, 'notes': '增补记录，不变更结论'})
        rebound = finished(client, create(client, DISCOVER, params))
        assert rebound['snapshot']['plan']['rebound'] == 1 and len(calls) == count
        assert {i['key'] for i in report(client)['issues']} == previous
        assert client.post(ADVICE + '/preview', json={'discovery_id': rebound['id']}).is_success
        store.fill_trace_outcome(tid, 'succeeded', '验收通过', 0)
        assert not report(client)['issues']
        plan = client.post(DISCOVER + '/preview', json=params).json()['plan']
        assert plan['raw_pending'] == 1 and plan['supplement_pending'] == 0

def test_supplement_omitted_receipts_are_bounded_and_not_positive_votes():
    from tracelens.workflows.discovery.fusion import fuse
    receipt = '{"status":"error","exit_code":3} operation failed'
    data = {'messages': [{'role': role, 'content': receipt} for role in ['user'] + ['tool'] * 7]}
    root = {'source': 'confirmed', 'summary': '已知结论', 'quote': '原始引用'}
    view = raw.window(data, 'T1', root)
    result = raw.Extraction(id='T1', findings=[], control=raw.Citation(step=1, quote=receipt))
    view['events'] = [{'step': 2, 'recovered': True}]
    view['steps'][3]['excerpt'] = True
    assert raw._probes(data, {**view, 'known_issue': None}, result) == []
    assert [f.step for f in raw._probes(data, view, result)] == [4, 5, 6]
    src = {'trace_id': 't', 'ref': 'R1', 'title': '服务轨迹', 'digest': 'v'}
    item = raw._materialize(src, data, view, result)

    async def ask(prompt, payload, check, stage):
        candidates = payload['executions'][0]['candidates']
        assert all(c['probe'] and 'candidate' not in c for c in candidates)
        return check({'reviews': [dict(id=c['id'], step=c['step'], reason='无明确操作输入', relation='uncertain')
                                  for c in candidates]})[0]

    model = SimpleNamespace(settings=SimpleNamespace(max_tokens=4096), language='zh', ask=ask)
    asyncio.run(fuse(model, {'t': root}, {'t': item}))
    assert item['samples'] == [] and len(item['fusion']) == 3


def test_unsettled_singleton_needs_actual_action_but_diagnosis_remains(work):
    app, store, calls, state = work
    tid, job, _ = diagnosed(TestClient(app), store, otel_trace('a' * 32), '仅完成标记')
    original = store.job(job)['result']
    original['attribution_check'] = {'version': 1, 'needs_review': True, 'layer': '工具执行', 'notes': [
        {'code': 'incomplete_evidence', 'message': '操作细节不完整', 'steps': [0]}]}
    store.update(job, status='completed', result=original)

    def respond(system, request):
        payload = json.loads(request)
        if 'checks' not in payload:
            return answer(system, request)
        check, = payload['checks']
        member, = check['members']
        assert check['kind'] == 'individual' and member['source'] == 'ai_unsettled'
        return {'checks': [{'id': check['id'], 'reason': '引用不能确认具体偏差',
                            'members': [{'id': member['id'], 'step': member['step'], 'role': 'unknown'}]}]}

    state['extra_request_reply'] = respond
    with TestClient(app) as client:
        done = finished(client, create(client, DISCOVER, release(include_raw=True)))
        assert done['status'] == 'completed' and done['snapshot']['included'] == 1
        row, = report(client)['current']['rows']
        assert row['id'] == tid and row['eligible'] and row['job_id'] == job
        assert not row['issues'] and store.reviews(job) == []
        assert sum('checks' in p for p in payloads(calls)) == 1

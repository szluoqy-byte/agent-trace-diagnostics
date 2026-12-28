"""Independent observations, grounded checks, and version-safe handoff."""

import asyncio
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient

from test_discovery import ADVICE, DISCOVER, create, discovery_reply, release, work
from test_improvement_tasks import diagnosed, finished
from test_quality import report, sample, set_version, workspace
from test_task_improvements import otel_trace
from test_trajdebug import provider
from tracelens.quality.observations import candidates, profile, recurrences
from tracelens.workflows.discovery.incremental import plan_update
from tracelens.workflows.discovery.verification import validate_checks, verify


def call(step, output, *, request='a', parent=None, name='inventory', start=None, end=None, status='completed'):
    return dict(span_id=f'c{step}', parent_id=parent, steps=[step], title=name, input={'id': request},
                output=output, kind='TOOL', status_code=status, start_offset_us=start if start is not None else step * 10,
                end_offset_us=end if end is not None else step * 10 + 9)


def record(key, outcome, *calls):
    return {'id': key, 'outcome': outcome, '_profile': profile({'adapter_source': {'calls': list(calls)}})}


def test_parallel_and_later_calls_require_nonoverlap_same_parent_request_and_actual_receipt():
    failure = {'error': 'TimeoutError: token=SECRET_123456'}
    r = record('a', 'failed', call(0, failure, end=18), call(1, 'ok'), call(2, 'ok', request='b'),
               call(3, 'ok', parent='other'), call(4, None))
    item, = r['_profile']['events'].values()
    event, = item['calls']
    assert event['concurrent'] and not event['recovered']
    success = record('b', 'succeeded', call(0, failure), call(1, failure), call(2, 'ok'))
    extra = record('c', 'unknown', call(0, failure))
    different = record('d', 'failed', call(0, failure, name='lookup'))
    clean = record('e', 'succeeded', call(1, 'ok'))
    group, = recurrences([r, success, extra, different, clean])
    stats = group['current']
    assert (stats['count'], stats['calls'], stats['exposed']) == (3, 4, 4)
    assert (stats['failed'], stats['succeeded'], stats['unknown'], stats['recovered']) == (1, 1, 1, 1)
    assert stats['exposed_succeeded'] == 2 and stats['failure_rate'] == 50
    assert stats['members'][1]['events'][0]['return_step'] == 2
    assert 'SECRET' not in json.dumps(group)
    assert not recurrences([r], [success]) and not recurrences([success])
    assert not recurrences([different, clean], [success, extra])[0]['current']['count']


def test_empty_and_no_progress_can_overlap_without_double_counting_or_using_missing_bodies():
    def run(key, status):
        return record(key, status, call(0, []), call(1, {}), call(2, 'waiting'),
                      call(3, 'waiting'), call(4, 'waiting'), call(5, 'waiting'))
    rows = [run('p', 'failed'), run('q', 'unknown')]
    signals = recurrences(rows)
    assert {s['family']: s['current']['calls'] for s in signals} == {'empty': 4, 'repeat': 8}
    assert all(s['current']['count'] == 2 for s in signals)
    assert not candidates(rows, {'samples': [{'id': 'E1', 'trace_id': 'p', 'step': 2}]})
    bad = record('c', 'succeeded', call(0, None), call(1, 'wait', end=23), call(2, 'wait'), call(3, 'wait'),
                 call(4, 'wait', request='new'), call(5, '', status='aborted'), call(6, {'error': 'cancelled'}))
    assert not bad['_profile']['events']


def test_message_fallback_ignores_user_text_and_unknown_mechanisms():
    data = {'messages': [{'role': 'user', 'content': '{"error":"TimeoutError"}'},
                         {'role': 'tool', 'name': 'search', 'content': '{"error":"aborted"}'},
                         {'role': 'tool', 'name': 'search', 'content': '{"error":"TimeOutError"}'}]}
    event, = profile(data)['events'].values()
    assert len(event['calls']) == 1 and event['calls'][0]['step'] == 2


def test_real_quality_api_no_diagnosis_required_follow_is_scoped_and_never_mints_an_issue(workspace):
    client, store = workspace
    first = sample(store, 'original', outcome='unknown')
    second = sample(store, 'parallel', outcome='succeeded')
    new = sample(store, 'fixed', outcome='succeeded')
    another = sample(store, 'other', agent='unrelated')
    set_version(client, [first, second], 'old')
    set_version(client, [new], 'new')
    with store.connect() as db:
        for tid in (first, second, another):
            receipt = {'role': 'tool', 'step': 5, 'name': 'search', 'content': '{"error":"TimeoutError: no body"}'}
            db.execute("UPDATE traces SET data=json_insert(data,'$.messages[#]',json(?)) WHERE id=?",
                       (json.dumps(receipt), tid))
    base = report(client, source='selection', trace_ids=[first])
    event, = base['signals']
    assert event['current']['count'] == 2 and not base['issues'] and '_profile' not in base['current']['rows'][0]
    watch = {'agent': base['agent'], 'label': '伪造标题', 'signal': event['key'], 'follow': True}
    assert client.put('/api/quality/follow', json={**watch, 'agent': '0' * 64}).status_code == 409
    assert client.put('/api/quality/follow', json=watch).is_success
    current = report(client, agent=base['agent'], agent_version='new', baseline='old')
    item, = current['signals']
    assert item['followed'] and item['label'] == event['label']
    assert item['baseline']['count'] == 2 and item['current']['exposed'] == 0 and not current['issues']
    assert not report(client, source='selection', trace_ids=[another])['signals']
    assert client.put('/api/quality/follow', json={**watch, 'follow': False}).is_success
    assert not report(client, agent=base['agent'], agent_version='new')['signals']


def test_invalid_reference_and_incomplete_positive_are_not_accepted():
    item = {'id': 'C1', 'members': [{'id': 'E1', 'step': 0}, {'id': 'E2', 'step': 3}]}
    payload = {'checks': [item]}
    raw = discovery_reply(payload)
    clean, issues = validate_checks(raw, payload)
    assert not issues
    raw['checks'][0]['members'][0]['reason'] = '额外说明不参与归组判断'
    assert validate_checks(raw, payload) == (clean, [])
    raw['checks'][0]['trigger'] = '  '
    assert validate_checks(raw, payload)[1] == ['verification']
    raw['checks'][0]['members'][0]['step'] = 3
    assert validate_checks(raw, payload)[1] == ['evidence']
    raw['checks'][0]['members'][0]['id'] = 'E2'
    assert validate_checks(raw, payload)[1] == ['evidence']


def test_verifier_can_overturn_a_model_merge_and_blocks_advice_and_tracking(work):
    app, store, calls, state = work
    client = TestClient(app)
    for n in (1, 2):
        diagnosed(client, store, otel_trace(f'{n:032x}'), f'提交后超时 #{n}')

    def disagree(_, raw):
        payload = json.loads(raw)
        response = discovery_reply(payload)
        if 'checks' in response:
            verdict, = response['checks']
            verdict['members'][0]['role'] = 'recovered'
            verdict['reason'] = '首次超时后已取到有效结果，最终未交付在其他环节。'
        return response

    state['extra_request_reply'] = disagree
    with TestClient(app) as client:
        run = finished(client, create(client, DISCOVER, release()))
        result, = run['results'].values()
        assert result['objections'][0]['conflict'] and len(result['unassigned_ids']) == 2
        assert len(calls) == 2 and not report(client)['issues']
        assert client.post(ADVICE + '/preview', json={'discovery_id': run['id']}).status_code == 409


def test_confirmed_event_link_reuses_the_primary_issue_while_changed_controls_trigger_recheck():
    samples = [dict(id=f'E{i}', trace_id=str(i), job_id=str(i), step=1, summary='未检查退款凭证',
                    source='confirmed', quote='receipt is empty') for i in (1, 2)]
    rows = [record(s['trace_id'], 'failed', call(1, [])) for s in samples]
    group = {'id': 'G1', 'issue_key': 'issue-a', 'label': '未检查凭证', 'member_ids': ['E1', 'E2'], 'priority': 'high'}
    agent = {'samples': samples}
    agent['signals'] = candidates(rows, agent)

    class Checker:
        language = 'zh'
        settings = SimpleNamespace(max_tokens=8192)

        async def ask(self, prompt, payload, validate, stage):
            assert stage == 'verification'
            assert 'issue-a' not in json.dumps(payload)
            assert {o['kind'] for o in payload['checks']} == {'diagnosis', 'event'}
            return validate(discovery_reply(payload))[0]

    cases = {s['id']: s for s in samples}
    checks, objections = asyncio.run(verify(Checker(), cases, [group], [], agent['signals'], {}))
    assert not objections and next(iter(checks.values()))['issue_key'] == group['issue_key']
    result = {'groups': [group], 'signal_reviews': checks}
    plan, _, prior, _ = plan_update(agent, agent, result, 'update', [])
    assert not plan['affected'] and prior['signal_reviews'] == checks
    rows.append(record('3', 'succeeded', call(1, [])))
    later = {**agent, 'signals': candidates(rows, agent)}
    plan, _, prior, _ = plan_update(later, agent, result, 'update', [])
    assert plan['model_count'] == plan['control_count'] == 2
    assert not prior.get('signal_reviews') and prior['groups'][0]['issue_key'] == 'issue-a'


def test_event_and_diagnosis_steps_are_distinct_and_disconnected_calls_do_not_promote():
    samples = [dict(id=f'E{i}', trace_id=str(i), job_id=str(i), step=6, summary='未核对渠道',
                    source='ai', quote='wrong channel') for i in (1, 2)]
    rows = [record(s['trace_id'], 'failed', call(0, {'error': 'TimeoutError: private data'})) for s in samples]
    signals = candidates(rows, {'samples': samples})

    class Checker:
        language = 'zh'
        settings = SimpleNamespace(max_tokens=8192)

        async def ask(self, prompt, payload, validate, stage):
            event, = payload['checks']
            assert 'private data' not in str(event)
            assert all(m['step'] == 0 and m['diagnosis_step'] == 6 for m in event['members'])
            bad = discovery_reply(payload)
            bad['checks'][0]['members'][0]['step'] = 6
            assert validate(bad)[1] == ['evidence']
            return validate(discovery_reply(payload))[0]

    checks, _ = asyncio.run(verify(Checker(), {s['id']: s for s in samples}, [], [], signals, {}))
    review, = checks.values()
    assert not review['supported'] and 'issue_key' not in review
    assert set(review['roles'].values()) == {'unknown'}


def test_incremental_candidates_compare_old_groups_and_require_full_member_verification():
    from tracelens.workflows.discovery.reconsider import reconsider
    cases = {f'E{i}': dict(id=f'E{i}', step=i, summary='多币种结算金额换算错误', quote=f'currency {i}', source='ai')
             for i in (1, 2, 3)}
    common = dict(id='H1', issue_key='retained', member_ids=['E1', 'E2'], label='金额换算错误', priority='medium')
    single = dict(id='G2', issue_key='incoming', member_ids=['E3'], label='金额比例错误', priority='high')
    prior = {'groups': [common]}

    class Checker:
        language = 'zh'
        settings = SimpleNamespace(max_tokens=8192)

        async def ask(self, prompt, payload, validate, stage):
            if stage == 'grouping':
                assert [s['id'] for s in payload['cases']] == ['E1', 'E3']
                return validate({'groups': [dict(label='金额换算错误', member_ids=['E1', 'E3'],
                                                 priority='high', basis='多币种结算使用错误单位')]})[0]
            assert len(payload['checks'][0]['members']) == 3
            return validate(discovery_reply(payload))[0]

    groups = [common, single]
    fallback = asyncio.run(reconsider(Checker(), '结算', cases, groups, [], prior, 'rules'))
    asyncio.run(verify(Checker(), cases, groups, [], [], prior, fallback=fallback))
    merged, = groups
    assert merged['issue_key'] == 'retained' and merged['verification']['checked'] == 3
    assert merged['priority'] == 'high' and len(common['member_ids']) == 2

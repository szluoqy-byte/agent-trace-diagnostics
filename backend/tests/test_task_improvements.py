import json
from pathlib import Path
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from test_deepagent import completion, export, span
from test_trajdebug import provider
from tracelens.config import Settings
from tracelens.main import create_app
from tracelens.trajectories.ingest import fingerprint, parse_upload
from tracelens.storage.sqlite import Store


TEMPLATES = Path(__file__).parents[2] / 'frontend' / 'public' / 'templates'


def delegated_trace():
    payload = export([
        {**span('api', 'API', 0, 12, response={'status': 'failed'}), 'service_name': 'gateway'},
        {**span('dispatcher', 'AGENT', 1, 11, parent='api', request={'message': 'Check the order'},
                 response={'info': {'finish': 'error'}}), 'service_name': 'dispatcher'},
        {**span('approval', 'AGENT', 2, 10, parent='dispatcher', response={'info': {'finish': 'error'}}),
         'service_name': 'approval-agent'},
        {**span('llm', 'LLM', 3, 7, parent='approval', response=completion('Skipped approval', 'stop')),
         'service_name': 'model-gateway'},
    ])
    [trace] = parse_upload(json.dumps(payload).encode(), 'delegated.json')
    trace.outcome = 'failed'
    return trace


def otel_trace(trace_id=None):
    envelope = json.loads((TEMPLATES / 'otel-genai-template.json').read_bytes())
    if trace_id:
        for item in envelope['resourceSpans'][0]['scopeSpans'][0]['spans']:
            item['traceId'] = trace_id
    [trace] = parse_upload(json.dumps(envelope).encode(), 'refund.json')
    trace.outcome = 'failed'
    return trace


def wait_for_report(client, route, status):
    deadline = monotonic() + 10
    while True:
        report = client.get(route).json()['report']
        if report['status'] not in {'queued', 'running'} or monotonic() >= deadline:
            assert report['status'] == status, (report['error'], report['results'])
            return report
        sleep(0.05)


def test_span_ownership_and_agent_backfill_keep_diagnosis_identity(tmp_path):
    trace = delegated_trace()
    assert trace.agent_identity.name == 'dispatcher'
    assert trace.messages[0].source_step == 'llm:span'
    assert otel_trace().agent_identity.name == 'refund-assistant'

    old_hash, old_payload = fingerprint(trace), trace.input_json()
    store = Store(tmp_path)
    trace_id = store.add_trace(trace)['id']
    with store.connect() as db:
        db.execute("UPDATE traces SET data=json_remove(data,'$.agent_identity') WHERE id=?", (trace_id,))
        db.execute("DELETE FROM workspace_meta WHERE key='trajectory_agent_identity_v1'")
    store = Store(tmp_path)
    saved = store.trace(trace_id)
    assert saved['data']['agent_identity']['name'] == 'dispatcher' and saved['hash'] == old_hash
    assert saved['data']['agent_identity']['span_id'] == 'dispatcher'
    assert trace.input_json() == old_payload
    assert store.trace_library(1, 10, 'dispatcher', 'all', 'all', 'all')['items'][0]['agent_name'] == 'dispatcher'


def test_library_outcome_edits_keep_task_diagnosis_and_suggestion_inputs(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, base_url='http://127.0.0.1:9/v1', model='fixture'))
    client = TestClient(app)
    store = app.state.store
    trace = delegated_trace()
    trace.outcome_deviation = '审批不符合验收标准'
    trace_id = store.add_trace(trace)['id']
    outcome = f'/api/trace-library/{trace_id}/outcome'
    created = client.post('/api/tasks', json={'name': '验收', 'trace_ids': [trace_id], 'start': True}).json()
    base = f"/api/tasks/{created['task_id']}/runs/{created['run_id']}"
    run_id = created['run_id']
    old_job = store.run_rows(run_id)[0]['job_id']
    original = {'schema_version': 2, 'algorithm': 'AgentDebugX', 'task_outcome': 'failed',
                'attribution': {'critical_step': 0, 'summary': '漏掉审批'},
                'evidence': [{'step': 0, 'quote': 'Skipped approval', 'original_matched': True}]}
    store.update(old_job, status='completed', result=original)
    before = client.get(base + '/improvements').json()
    assert not before['stale'] and before['report'] is None
    assert before['preview']['agents'][0]['sampled'] == 1
    assert 'samples' not in before['preview']['agents'][0]
    report = client.post(base + '/improvements').json()
    assert store.claim_task_improvement()['snapshot']['included'] == 1
    store.update_task_improvement(report['id'], {}, status='completed')

    assert client.patch(outcome, json={'outcome': 'succeeded', 'expected_revision': 0}).status_code == 200
    assert store.trace(trace_id)['data']['outcome_deviation'] == ''
    assert store.add_trace(trace)['id'] == trace_id
    archived = client.get(f'/api/jobs/{old_job}/export').json()
    assert archived['trace']['data']['outcome'] == 'failed'
    assert archived['trace']['data']['outcome_deviation'] == trace.outcome_deviation
    assert archived['job']['result'] == original
    detail = client.get(f'/api/trace-library/{trace_id}/diagnosis').json()
    assert detail['trace']['data']['outcome'] == 'succeeded'
    assert detail['job']['business_outdated'] is True
    library = client.get('/api/trace-library', params={'diagnosis': 'outdated'}).json()
    assert [item['id'] for item in library['items']] == [trace_id]
    assert library['items'][0]['critical_step'] is None
    current = client.get(base + '/improvements').json()
    assert not current['stale'] and current['preview'] is None
    saved = current['report']
    assert saved['snapshot']['agents'][0]['samples'][0]['outcome_deviation'] == trace.outcome_deviation
    assert saved['id'] == report['id'] and saved['snapshot']['included'] == 1
    assert store.task_improvement_snapshot(run_id, '') == saved['snapshot']
    listing = client.get(base + '/traces').json()
    selected = listing['items'][0]
    assert selected['diagnosis'] == 'completed' and selected['critical_step'] == 0 and selected['outcome'] == 'failed'
    assert listing['status'] == 'completed' and listing['counts']['business_failed'] == 1
    task_detail = client.get(base + '/traces/' + trace_id).json()
    assert task_detail['trace']['data']['outcome'] == 'failed'
    assert task_detail['trace']['data']['outcome_deviation'] == trace.outcome_deviation
    assert task_detail['job']['business_outdated'] is False
    assert client.get(base + '/export').json()['trajectories'][0]['trace']['data']['outcome'] == 'failed'
    review = {'decision': 'rejected', 'critical_step': None, 'summary': '驳回', 'category': ''}
    assert client.post(f'/api/jobs/{old_job}/reviews', json=review).status_code == 200
    stale = client.get(base + '/improvements').json()
    assert stale['stale'] and stale['report'] == saved
    assert stale['preview']['exclusions'] == {'rejected': 1} and stale['preview']['included'] == 0
    reviewed = client.post(base + '/reviews', json={'decision': 'confirmed', 'trace_ids': [trace_id]}).json()
    assert reviewed['updated'] == 1
    confirmed = store.task_improvement_snapshot(run_id, '')['agents'][0]['samples'][0]
    assert confirmed['review_id'] and confirmed['step'] == 0 and confirmed['source'] == 'confirmed'
    refreshed = client.get(base + '/improvements').json()
    assert refreshed['stale'] and refreshed['preview']['agents'][0]['human'] == 1

    launched = client.post(base + '/actions', json={'action': 'diagnose', 'trace_ids': [trace_id]})
    assert launched.json()['enqueued'] == 0
    regenerated = client.post(f'/api/jobs/{old_job}/regenerate').json()
    assert regenerated['business_input'] == store.job(old_job)['business_input']
    store.update(regenerated['id'], status='failed')
    retried, = client.post(base + '/actions', json={'action':'retry_failed'}).json()['job_ids']
    assert store.job(retried)['business_input'] == regenerated['business_input']
    store.update(retried, status='completed', result=original)

    rerun = client.post(f"/api/tasks/{created['task_id']}/runs", json={}).json()['run_id']
    rerun_job = store.run_rows(rerun)[0]['job_id']
    assert store.job(rerun_job)['business_input'] == regenerated['business_input']
    assert client.get(base + '/export').json()['trajectories'][0]['trace']['data']['outcome'] == 'failed'

    new_task = client.post('/api/tasks', json={'name':'复验', 'trace_ids':[trace_id], 'start':True}).json()
    assert new_task['task_id'] != created['task_id']
    new_job = store.run_rows(new_task['run_id'])[0]['job_id']
    assert store.job(new_job)['business_input'] == {
        'outcome': 'succeeded', 'outcome_deviation': '', 'business_revision': 1,
    }


def test_task_suggestions_use_verified_multi_engine_evidence_and_retry_per_agent(tmp_path, provider):
    endpoint, requests, state = provider
    app = create_app(Settings(data_dir=tmp_path, base_url=endpoint, api_key='fixture-key',
                              model='fixture-model', headers={'X-Tenant': 'fixture'}, max_retries=0,
                              request_parameters={'temperature': 0.5, 'reasoning_effort': 'low'}))
    client = TestClient(app)
    store = app.state.store
    first, second = delegated_trace(), otel_trace()
    pending = otel_trace('e' * 32)
    traces = [first, second, pending]
    trace_ids = [store.add_trace(trace)['id'] for trace in traces]
    created = client.post('/api/tasks', json={'name': 'Agent improvements', 'trace_ids': trace_ids, 'start': True,
                                               'goal': 'Check approval', 'prompt_language': 'zh'})
    assert created.status_code == 200, created.text
    task_id, run_id = (created.json()[key] for key in ('task_id', 'run_id'))
    assert [row['agent_name'] for row in store.run_rows(run_id)] == ['dispatcher', 'refund-assistant', 'refund-assistant']
    for index, (row, trace) in enumerate(zip(store.run_rows(run_id), traces, strict=True)):
        step = 0 if index == 0 else 1
        quote = 'Skipped approval' if index == 0 else trace.messages[step].content
        report = {'schema_version': 2, 'algorithm': 'AgentDebugX', 'attribution': {'critical_step': step, 'summary': '失效的审批检查'},
                  'instances': [], 'evidence': [{'step': step, 'quote': quote, 'original_matched': True}]}
        if index:
            report['comparison'] = {'state': 'aligned' if index == 1 else 'different', 'primary': 'agentdebugx'}
        if index == 1:
            report['engine_runs'] = {'agentdebugx': {'status': 'completed'}, 'chief': {
                'status': 'completed', 'report': {'attribution': {'critical_step': step}},
            }}
            report['synthesis'] = {'status': 'completed', 'summary': '综合结论',
                                   'evidence': report.pop('evidence')}
        if index == 2:
            report['comparison']['engines'] = ['agentdebugx', 'chief']
            report['engine_runs'] = {'chief': {'status': 'completed', 'report': {
                'attribution': {'critical_step': 0, 'summary': '另一个候选步骤'},
            }}}
        store.update(row['job_id'], status='completed', result=report)

    allow_refund = False

    def answer(system, user):
        prompt = json.loads(user)
        if 'cases' in prompt:
            assert '失败机制' in system
            return {'groups': [{'label': '缺少审批', 'priority': 'high', 'member_ids': ['E1', 'E2']}],
                    'unassigned_ids': []}
        assert system.startswith('为当前 Agent')
        evidence_id = 'E99' if prompt['agent'] == 'refund-assistant' and not allow_refund else 'E1'
        target = {'group_id': 'G1'} if 'groups' in prompt else {}
        return {'suggestions': [{**target, 'priority': 'high', 'problem': '审批缺失', 'change': '增加审批检查',
                                 'verification': '重放缺少审批的请求', 'evidence_ids': [evidence_id]}]}

    state['extra_request_reply'] = answer
    route = f'/api/tasks/{task_id}/runs/{run_id}/improvements'

    with TestClient(app) as client:
        submitted = client.post(route)
        assert submitted.status_code == 200, submitted.text
        report = wait_for_report(client, route, 'partial')
        assert report['snapshot']['included'] == 3 and not report['snapshot']['exclusions']
        assert {group['agent']['name'] for group in report['snapshot']['agents']} == {'dispatcher', 'refund-assistant'}
        refund = next(group for group in report['snapshot']['agents'] if group['agent']['name'] == 'refund-assistant')
        unreviewed = next(sample for sample in refund['samples'] if sample['trace_id'] == trace_ids[2])
        assert unreviewed['review_id'] is None and unreviewed['step'] == 1
        assert '问题组或其证据不匹配' in report['results'][refund['key']]['error']
        assert report['results'][refund['key']]['failed_group_ids'] == ['G1']
        assert len(requests) == 4
        refund_requests = [call['request']['messages'] for call in requests
                           if json.loads(call['request']['messages'][1]['content'])['agent'] == 'refund-assistant']
        sent = json.loads(refund_requests[1][1]['content'])['groups'][0]['evidence']
        assert {item['source'] for item in sent} == {'ai_agreed', 'ai_unsettled'}
        assert all('trace_id' not in item and 'job_id' not in item for item in sent)
        assert len(refund_requests) == 3 and '引用仅限该组' in refund_requests[-1][0]['content']
        allow_refund = True
        assert client.post(route).status_code == 200
        regenerated = wait_for_report(client, route, 'completed')
        assert len(requests) == 6
        assert all(call['request']['model'] == 'fixture-model' and call['headers']['x-tenant'] == 'fixture' for call in requests)
        assert all(call['request']['temperature'] == 0.5 and call['request']['reasoning_effort'] == 'low' for call in requests)
        assert all(result['suggestions'][0]['trace_count'] == 1 for result in regenerated['results'].values())
        assert regenerated['id'] != report['id'] and regenerated['snapshot'] == report['snapshot']
        assert client.get(route, params={'report_id': report['id']}).json()['report']['status'] == 'partial'
        job_id = store.run_rows(run_id)[2]['job_id']
        edited = client.post(f'/api/jobs/{job_id}/reviews', json={'decision':'modified', 'critical_step':0,
                             'summary':'人工核对后修正结论', 'category':'验收偏差'})
        assert edited.status_code == 200, edited.text
        snapshot = store.task_improvement_snapshot(run_id, '')
        corrected = next(sample for group in snapshot['agents'] for sample in group['samples']
                         if sample['trace_id'] == trace_ids[2])
        assert corrected['step'] == 0 and corrected['summary'] == '人工核对后修正结论'
        assert corrected['source'] == 'modified' and corrected['quote_kind'] == 'step_excerpt'
        assert corrected['review_id'] and corrected['quote'] == pending.messages[0].content.strip()[:600]
        assert client.delete('/api/tasks/' + task_id).status_code == 200


@pytest.mark.parametrize('supports_json_mode', [True, False])
@pytest.mark.parametrize('stream', [False, True])
def test_frozen_v4_suggestions_resume_after_truncation_with_all_ten_evidence_refs(tmp_path, provider, supports_json_mode, stream):
    endpoint, requests, state = provider
    app = create_app(Settings(data_dir=tmp_path, base_url=endpoint, api_key='fixture-key',
                              model='fixture-model', max_tokens=6000, max_retries=0, stream=stream))
    store = app.state.store
    traces = []
    for sequence in range(10):
        payload = export([
            span('api', 'API', 0, 5, response={'error': f'Gateway failure {sequence}'}),
            {**span('agent', 'AGENT', 1, 4, parent='api', response={'info': {'finish': 'error'}}),
             'service_name': 'approval-agent'},
        ])
        [trace] = parse_upload(json.dumps(payload).encode(), f'gateway-{sequence}.json')
        trace.outcome = 'failed'
        traces.append(trace)
    ids = [store.add_trace(trace)['id'] for trace in traces]
    client = TestClient(app)
    submission = client.post('/api/tasks', json={'name': 'Gateway failures', 'trace_ids': ids, 'start': True,
                                                  'prompt_language': 'zh'})
    assert submission.status_code == 200, submission.text
    task_id, run_id = (submission.json()[key] for key in ('task_id', 'run_id'))
    for row, trace in zip(store.run_rows(run_id), traces, strict=True):
        assert row['agent_name'] == 'approval-agent'
        step = next(i for i, message in enumerate(trace.messages) if message.source_step == 'api:span')
        report = {'schema_version': 2, 'algorithm': 'AgentDebugX',
                  'attribution': {'critical_step': step, 'summary': 'Gateway failure'},
                  'evidence': [{'step': step, 'quote': trace.messages[step].content, 'original_matched': True}]}
        store.update(row['job_id'], status='completed', result=report)

    evidence_ids = [f'E{index}' for index in range(1, 11)]
    answer = {'suggestions': [{'priority': 'high', 'problem': '调用失败', 'change': '处理网关异常',
                               'verification': '重放失败调用', 'evidence_ids': evidence_ids}]}
    state['extra_request_reply'] = lambda _system, _user: '建议如下\n```json\n' + json.dumps(answer) + '\n```'
    state['reject_json_mode'] = not supports_json_mode

    def truncate_first_completion(response):
        if len(requests) == (1 if supports_json_mode else 2):
            response['choices'][0]['finish_reason'] = 'length'
            response['choices'][0]['message']['content'] = '{"suggestions": ['

    state['override_response'] = truncate_first_completion
    route = f'/api/tasks/{task_id}/runs/{run_id}/improvements'
    snapshot = store.task_improvement_snapshot(run_id, '')
    snapshot['version'] = 'agent-improvements-v4'
    store.enqueue_task_improvement(task_id, run_id, 'fixture-model', snapshot)
    with TestClient(app) as client:
        report = wait_for_report(client, route, 'completed')

    assert report['snapshot']['included'] == 10
    assert report['snapshot']['exclusions'] == {}
    [group] = report['snapshot']['agents']
    assert [sample['id'] for sample in group['samples']] == evidence_ids
    [suggestion] = report['results'][group['key']]['suggestions']
    assert suggestion['evidence_ids'] == evidence_ids and suggestion['trace_count'] == 10
    sent = [call['request'] for call in requests]
    assert all(request['stream'] is stream for request in sent)
    assert sent[0]['response_format'] == {'type': 'json_object'}
    assert [call['max_tokens'] for call in sent] == ([4096, 6000] if supports_json_mode else [4096, 4096, 6000])
    assert ('response_format' in sent[-1]) is supports_json_mode
    assert '上次输出被截断' in sent[-1]['messages'][0]['content']
    assert ', '.join(evidence_ids) in sent[-1]['messages'][0]['content']
    assert report['results'][group['key']]['usage'] == {
        'requests': len(requests), 'prompt_tokens': 20, 'completion_tokens': 10,
    }


def test_sample_distribution_preserves_late_evidence_and_human_conclusions():
    from tracelens.workflows.improvements.scope import sample_cases

    case = dict(category='', summary='same', quote='same', source='ai', outcome_deviation='')
    cases = [dict(case, trace_id=i) for i in range(40)]
    cases.extend([dict(case, trace_id=40, outcome_deviation='missing output'),
                  dict(case, trace_id=41, category='policy'),
                  dict(case, trace_id=42, source='modified')])
    selected = sample_cases(cases, limit=3)
    assert len(selected) == 3
    assert [r['trace_id'] for r in selected[:3]] == [42, 41, 40]
    assert len(sample_cases(cases[:40], limit=3)) == 1
    varied = [dict(case, quote=f'error in request {i}') for i in range(24)]
    varied.append(dict(case, summary='another failure'))
    assert sample_cases(varied, limit=3)[1]['summary'] == 'another failure'


def test_partial_agent_keeps_only_grounded_items_and_can_retry(tmp_path, provider):
    endpoint, requests, state = provider
    app = create_app(Settings(data_dir=tmp_path, base_url=endpoint, model='fixture', max_retries=0))
    trace = delegated_trace()
    trace.task_description = '请审核' + 'x' * 700 + '并回复'
    trace.outcome_deviation = '未收到审批结果'
    trace_id = app.state.store.add_trace(trace)['id']
    created = TestClient(app).post('/api/tasks', json={'name':'审批', 'trace_ids':[trace_id], 'start':True,
                                                        'prompt_language':'en'}).json()
    run_id = created['run_id']
    route = f"/api/tasks/{created['task_id']}/runs/{run_id}/improvements"
    job_id = app.state.store.run_rows(run_id)[0]['job_id']
    report = {'schema_version':2, 'algorithm':'AgentDebugX', 'attribution':{'critical_step':0, 'summary':'漏审批'},
              'input_snapshot':{'messages':[{'content':'来自诊断快照的原文'}]},
              'evidence':[{'step':0, 'quote':'诊断快照', 'original_matched':True}]}
    app.state.store.update(job_id, status='completed', result=report)
    item = dict(priority='low', problem='审批遗漏', change='补审批', verification='收到结果', evidence_ids=['E1'])
    valid = [item, dict(item, priority='medium', problem='未通知'), dict(item, priority='high')]
    state['extra_request_reply'] = lambda *_: {'suggestions': valid + [
        dict(item, evidence_ids=['E1', 'E2'], problem='越界'), dict(item, verification='')]}
    with TestClient(app) as client:
        assert client.post(route).status_code == 200
        saved = wait_for_report(client, route, 'partial')
        result, = saved['results'].values()
        assert result['status'] == 'partial' and result['discarded'] == 2
        assert [s['priority'] for s in result['suggestions']] == ['high', 'medium']
        assert result['suggestions'][0]['trace_count'] == 1 and len(requests) == 2
        system, user = requests[0]['request']['messages']
        assert 'post-run feedback' in system['content']
        sent, = json.loads(user['content'])['evidence']
        assert sent['outcome_deviation'] == trace.outcome_deviation and sent['quote'] == '诊断快照'
        assert sent['task_description'].endswith('并回复') and len(sent['task_description']) == 320
        state['extra_request_reply'] = lambda *_: {'suggestions': [item]}
        assert client.post(route).status_code == 200
        wait_for_report(client, route, 'completed')
        assert len(requests) == 3

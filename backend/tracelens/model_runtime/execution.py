"""Freeze analysis settings and resolve credentials from the selected connection."""
from dataclasses import replace
from tracelens.diagnosis.engines.agentdebugx import AGENTDEBUGX_COMMIT, AGENTDEBUGX_VERSION
from tracelens.diagnosis.engines.chief import CHIEF_COMMIT, CHIEF_VERSION
from tracelens.diagnosis.modes import MODE_ENGINES
from tracelens.diagnosis.engines.agentdebugx.prompts import prompt_profile
from tracelens.diagnosis.engines.chief.prompts import prompt_profile as chief_prompt_profile
from tracelens.model_runtime.connections import ENVIRONMENT_ID
from tracelens.diagnosis.engines.trajdebug.report import ENGINE_VERSION, UPSTREAM_COMMIT

FIELDS = ('base_url', 'model', 'prompt_language', 'max_retries', 'timeout', 'llm_concurrency', 'max_tokens',
          'cluster_json_mode', 'request_parameters', 'stream')
RUNTIME_FIELDS = ('concurrency', 'max_retries', 'timeout', 'llm_concurrency', 'max_tokens', 'cluster_json_mode')
ENVIRONMENT_FIELDS = (*RUNTIME_FIELDS, 'stream')


def connection_settings(settings, connection):
    runtime = {key: connection['runtime'][key] for key in RUNTIME_FIELDS if key in connection['runtime']}
    return replace(settings, base_url=connection['base_url'], model=connection['model'],
                   api_key=connection['api_key'], headers=connection.get('headers', {}),
                   request_parameters=connection.get('request_parameters', {}), stream=connection.get('stream', False), **runtime)


def active_execution(store, settings):
    connection = store.model_connections.default()
    if connection is None:
        return settings, None
    return connection_settings(settings, connection), connection['id']


def selected_execution(store, settings, connection_id):
    active, active_id = active_execution(store, settings)
    if connection_id is None or connection_id == active_id:
        return active, active_id
    if connection_id == ENVIRONMENT_ID and settings.ready:
        selected = settings
    elif connection := store.model_connections.get(connection_id):
        selected = connection_settings(settings, connection)
    else:
        raise ValueError('所选诊断模型不可用，请重新选择。')
    return replace(selected, concurrency=active.concurrency, llm_concurrency=active.llm_concurrency), connection_id


def load_runtime_settings(store, settings):
    values = store.runtime_settings(settings, ENVIRONMENT_FIELDS)
    return replace(settings, **values)


def runtime_snapshot(settings):
    return {key: getattr(settings, key) for key in RUNTIME_FIELDS}


def snapshot(settings, connection_id=None, prompt_language=None, diagnosis_mode=None):
    config = {**{k: getattr(settings, k) for k in FIELDS}, 'concurrency': settings.concurrency,
              'engine': ENGINE_VERSION, 'upstream_commit': UPSTREAM_COMMIT}
    if prompt_language is not None:
        config['prompt_language'] = prompt_language
    if connection_id is not None:
        config['model_connection_id'] = connection_id
    if diagnosis_mode is not None:
        engines = MODE_ENGINES[diagnosis_mode]
        config['diagnosis_mode'] = diagnosis_mode
        if "agentdebugx" in engines:
            config.update(agentdebugx_version=AGENTDEBUGX_VERSION, agentdebugx_commit=AGENTDEBUGX_COMMIT,
                          agentdebugx_prompt_profile=prompt_profile(config['prompt_language']))
        if engines[0] == "agentdebugx":
            config.update(engine=f'agentdebugx-{AGENTDEBUGX_VERSION}', upstream_commit=AGENTDEBUGX_COMMIT)
        if "chief" in engines:
            config.update(chief_version=CHIEF_VERSION, chief_commit=CHIEF_COMMIT,
                          chief_prompt_profile=chief_prompt_profile(config['prompt_language']))
        if engines[0] == "chief":
            config.update(engine=CHIEF_VERSION, upstream_commit=CHIEF_COMMIT)
    return config


def job_settings(store, settings, job_id):
    return run_settings(store, settings, store.job_config(job_id))


def run_settings(store, settings, config):
    if not config or 'base_url' not in config:
        return settings
    # Snapshots keep request parameters. Both shared limits follow the active diagnosis model.
    frozen = {k: config[k] for k in FIELDS if k in config and k != 'llm_concurrency'}
    # Runs created before the transport selector always used a buffered completion.
    frozen.setdefault('stream', False)
    active, _ = active_execution(store, settings)
    frozen.update(concurrency=active.concurrency, llm_concurrency=active.llm_concurrency)
    connection_id = config.get('model_connection_id')
    if connection_id and connection_id != ENVIRONMENT_ID:
        connection = store.model_connections.get(connection_id)
        if connection and connection['base_url'] == frozen['base_url'] and connection['model'] == frozen.get('model'):
            return replace(settings, **frozen, api_key=connection['api_key'], headers=connection.get('headers', {}))
    elif (connection_id is None or settings.ready) and frozen['base_url'].rstrip('/') == settings.base_url.rstrip('/'):
        return replace(settings, **frozen)
    return replace(settings, **{**frozen, 'base_url': '', 'api_key': '', 'headers': {}})

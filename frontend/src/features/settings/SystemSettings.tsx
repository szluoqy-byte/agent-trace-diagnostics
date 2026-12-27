import {Fragment, useMemo, useState} from 'react'
import type {FormEvent} from 'react'
import ActionMenu from '../../components/ActionMenu'
import {ArrowLeft, Plus, Star, Trash2} from 'lucide-react'
import {api, post, put} from '../../api'
import {Dialog} from '../../components/Dialog'
import Tabs from '../../components/Tabs'
import {Badge, useResource, useWorkspace} from '../../workspace'
import CacheSettings from './CacheSettings'

const settingsTabs = [
  {id:'diagnosis', label:'诊断分析模型配置'},
  {id:'playground', label:'Playground 模型配置'},
  {id:'cache', label:'缓存管理'},
] as const
type SettingsTab = typeof settingsTabs[number]['id']
type ModelPurpose = Exclude<SettingsTab, 'cache'>

const runtimeFields = [
  {id:'concurrency', label:'轨迹并发上限', min:1, max:8, help:'同时处理的诊断作业数量。'},
  {id:'llm_concurrency', label:'模型请求并发上限', min:1, max:16, help:'诊断、综合分析、改进建议和连接测试共用。'},
  {id:'max_retries', label:'请求重试次数', min:0, max:5, help:'模型请求失败后的自动重试次数。'},
  {id:'timeout', label:'请求超时（秒）', min:5, max:600, help:'单次模型请求的最长等待时间。'},
  {id:'max_tokens', label:'单次输出上限', min:1024, max:131072, help:'单次模型请求允许生成的最大 token 数。'},
] as const
type RuntimeNumber = typeof runtimeFields[number]['id']
type RuntimeSettings = Record<RuntimeNumber, number> & {cluster_json_mode:boolean}
type RuntimeDraft = Record<RuntimeNumber, string> & {cluster_json_mode:boolean}

interface ModelConfiguration {
  id: string
  name: string
  base_url: string
  model: string
  has_key: boolean
  has_headers: boolean
  headers?: Record<string, string | null>
  stream?: boolean
  request_parameters?: Record<string, unknown>
  is_default: boolean
  runtime?: RuntimeSettings
}

interface TestResult {
  ok: boolean
  message: string
}

function modelPath(purpose: ModelPurpose, suffix = '') {
  return '/model-configurations' + suffix + (purpose === 'playground' ? '?purpose=playground' : '')
}

function runtimeDraft(runtime?: RuntimeSettings, defaults?: RuntimeSettings): RuntimeDraft {
  return {
    concurrency: runtime ? String(runtime.concurrency) : '',
    llm_concurrency: runtime ? String(runtime.llm_concurrency) : '',
    max_retries: runtime ? String(runtime.max_retries) : '',
    timeout: runtime ? String(runtime.timeout) : '',
    max_tokens: runtime ? String(runtime.max_tokens) : '',
    cluster_json_mode: runtime?.cluster_json_mode ?? defaults?.cluster_json_mode ?? false,
  }
}

function runtimePayload(value: RuntimeDraft) {
  return {
    ...Object.fromEntries(runtimeFields.map(({id}) => [id, value[id] === '' ? null : Number(value[id])])),
    cluster_json_mode:value.cluster_json_mode,
  }
}

export default function SystemSettings({onBack, initialPurpose = 'diagnosis'}: {onBack?: () => void; initialPurpose?: ModelPurpose}) {
  const [tab, setTab] = useState<SettingsTab>(initialPurpose)
  return <>
    <div className="ws-heading">
      <h1>系统设置</h1>
      {onBack ? <button className="secondary" onClick={onBack}><ArrowLeft size={15}/>返回上一页</button> : null}
    </div>
    <Tabs id="settings-model" label="设置分类" className="ws-tabs settings-model-tabs"
      items={[...settingsTabs]} active={tab} onChange={id=>setTab(id as SettingsTab)}/>
    <div key={tab} className="ws-settings-body ws-content-scroll" role="tabpanel"
      id={`settings-model-panel-${tab}`} aria-labelledby={`settings-model-tab-${tab}`}>
      {tab === 'cache' ? <CacheSettings/> : <ModelConfigurations purpose={tab}/>}
    </div>
  </>
}

function ModelConfigurations({purpose}: {purpose:ModelPurpose}) {
  const {version, busy, action, refresh} = useWorkspace()
  const {data, error} = useResource<{items:ModelConfiguration[]; runtime_defaults?:RuntimeSettings}>(modelPath(purpose), version)
  const [editing, setEditing] = useState<ModelConfiguration | 'new' | null>(null)
  const [testing, setTesting] = useState('')
  const [results, setResults] = useState<Record<string, TestResult>>({})
  const diagnosis = purpose === 'diagnosis'
  const close = () => setEditing(null)

  function edit(item:ModelConfiguration) {
    setEditing(item)
    if (results[item.id]) setResults(old => {
      const next = {...old}
      delete next[item.id]
      return next
    })
  }

  async function test(id: string) {
    setTesting(id)
    setResults(old => ({...old, [id]: {ok:true, message:'正在测试连接…'}}))
    try {
      await post(modelPath(purpose, `/${id}/test`))
      setResults(old => ({...old, [id]: {ok:true, message:'连接正常，模型已返回有效的 JSON 对象。'}}))
    } catch (error) {
      setResults(old => ({...old, [id]: {ok:false, message:(error as Error).message}}))
    } finally {
      setTesting('')
    }
  }

  return <>
    <section className="ws-surface model-settings" aria-label={diagnosis ? '诊断分析模型列表' : 'Playground 模型列表'}>
      <div className="model-settings-heading">
        <p>{diagnosis ? '新任务预选默认模型，并沿用其并发上限。' : '调试模型与诊断模型独立配置。'}</p>
        <button className="primary" onClick={()=>setEditing('new')} disabled={!data || busy}><Plus size={16}/>添加模型配置</button>
      </div>
      {error ? <div className="model-settings-empty" role="alert">{error} <button className="text-button" onClick={refresh}>重新加载</button></div> : null}
      {data?.items.length ? <ul className="model-connections">
        {data.items.map(item => {
          const result = results[item.id]
          const environment = item.id === 'environment'
          const runtime = item.runtime
          return <li key={item.id} className="model-connection">
            <div className="model-connection-details">
              <div className="model-connection-title"><h2>{item.name}</h2>
                {item.is_default ? <Badge value="completed">默认模型</Badge> : null}
              </div>
              <dl>
                {item.model!==item.name?<><dt>模型标识</dt><dd>{item.model}</dd></>:null}
                <dt>接口地址</dt><dd>{item.base_url}</dd>
                <dt>响应方式</dt><dd>{item.stream ? '流式' : '非流式'}</dd>
                <dt>API 密钥</dt><dd>{item.has_key ? '已配置' : '未配置'}</dd>
                {item.has_headers?<><dt>自定义 Header</dt><dd>已配置</dd></>:null}
                {Object.keys(item.request_parameters??{}).length>0?<><dt>请求参数</dt><dd>{Object.keys(item.request_parameters??{}).length} 项</dd></>:null}
              </dl>
              {runtime ? <details className="model-runtime-summary">
                <summary>运行参数</summary>
                <dl>{runtimeFields.map(({id, label})=><Fragment key={id}><dt>{label}</dt><dd>{runtime[id]}</dd></Fragment>)}
                  <dt>聚类 JSON 模式</dt><dd>{runtime.cluster_json_mode ? '已开启' : '已关闭'}</dd>
                </dl>
              </details> : null}
              {result ? <p className={result.ok ? 'muted' : 'error-inline'} role={result.ok ? 'status' : 'alert'}>{result.message}</p> : null}
            </div>
            <div className="ws-actions model-connection-actions">
              <button className="secondary small" disabled={busy || !!testing} onClick={()=>void test(item.id)}>
                {testing === item.id ? '正在测试…' : '测试连接'}
              </button>
              <button className="secondary small" disabled={busy || !!testing} onClick={()=>edit(item)}>
                {environment ? '编辑运行参数' : '编辑'}
              </button>
              {!item.is_default||!environment?<ActionMenu label={item.name+' 的更多操作'}>
                {!item.is_default?<button type="button" disabled={busy||!!testing}
                  onClick={()=>void action(()=>post(modelPath(purpose,`/${item.id}/default`)),'已更新默认模型')}>
                  <Star size={15}/>设为默认</button>:null}
                {!environment?<button type="button" className="ws-delete-link" disabled={busy||!!testing}
                  onClick={()=>{if(window.confirm(`确定删除模型配置“${item.name}”吗？`)) void action(
                    ()=>api(modelPath(purpose,`/${item.id}`),{method:'DELETE'}),'已删除模型配置')}}>
                  <Trash2 size={15}/>删除模型配置</button>:null}
              </ActionMenu>:null}
            </div>
          </li>
        })}
      </ul> : !error ? <p className="model-settings-empty" role="status">{data ? '暂无模型配置。' : '正在加载模型配置…'}</p> : null}
    </section>
    {editing && editing !== 'new' && editing.id === 'environment' && editing.runtime ? (
      <EnvironmentRuntimeForm runtime={editing.runtime} initialStream={editing.stream ?? false} onClose={close}/>
    ) : editing === 'new' ? <ModelConfigurationForm purpose={purpose} defaults={data?.runtime_defaults}
      onClose={close} first={!data?.items.length}/> : editing ? <SavedModelForm purpose={purpose}
      id={editing.id} defaults={data?.runtime_defaults} onClose={close}/> : null}
  </>
}

function SavedModelForm({purpose, id, defaults, onClose}: {
  purpose:ModelPurpose; id:string; defaults?:RuntimeSettings; onClose:()=>void
}) {
  const [attempt, setAttempt] = useState(0)
  const {data, error} = useResource<ModelConfiguration>(modelPath(purpose, `/${id}`), attempt)
  if (!data) return <Dialog title="编辑模型配置" onClose={onClose}>
    <div className="modal-body">
      {error ? <p className="error-inline" role="alert">{error} <button className="text-button"
        onClick={()=>setAttempt(n=>n+1)}>重新加载</button></p> : <p role="status">正在读取模型配置…</p>}
    </div>
  </Dialog>
  return <ModelConfigurationForm purpose={purpose} configuration={data} defaults={defaults} first={false} onClose={onClose}/>
}

function RuntimeFields({value, defaults, onChange, disabled, required = false}: {
  value:RuntimeDraft; defaults?:RuntimeSettings; onChange:(value:RuntimeDraft)=>void; disabled:boolean; required?:boolean
}) {
  return <fieldset className="model-runtime-fields" disabled={disabled}>
    <legend>运行参数</legend>
    <div className="runtime-settings-grid">
      {runtimeFields.map(field => <label key={field.id}>{field.label}
        <input type="number" min={field.min} max={field.max} step={field.id === 'timeout' ? 'any' : 1}
          required={required} placeholder={defaults ? `默认 ${defaults[field.id]}` : undefined} value={value[field.id]}
          onChange={event=>onChange({...value, [field.id]:event.target.value})}/>
        <small>{field.help}</small>
      </label>)}
      <label className="ws-check runtime-json-mode"><input type="checkbox" checked={value.cluster_json_mode}
        onChange={event=>onChange({...value, cluster_json_mode:event.target.checked})}/>
        <span>强制聚类阶段使用 JSON<small>适用于要求 JSON 响应格式的模型服务。</small></span></label>
    </div>
  </fieldset>
}

function StreamMode({stream, onChange, disabled}: {stream:boolean; onChange:(stream:boolean)=>void; disabled:boolean}) {
  return <fieldset className="ws-choice-group model-stream-mode" disabled={disabled}>
    <legend>响应方式</legend>
    <label className="ws-radio"><input type="radio" name="stream" value="false" checked={!stream}
      onChange={()=>onChange(false)}/>非流式</label>
    <label className="ws-radio"><input type="radio" name="stream" value="true" checked={stream}
      aria-describedby="model-stream-help" onChange={()=>onChange(true)}/>流式</label>
    <p id="model-stream-help" className="ws-help">流式请求收齐后一次展示结果。</p>
  </fieldset>
}

function EnvironmentRuntimeForm({runtime, initialStream, onClose}: {
  runtime:RuntimeSettings; initialStream:boolean; onClose:()=>void
}) {
  const {busy, action} = useWorkspace()
  const [value, setValue] = useState(()=>runtimeDraft(runtime))
  const [stream, setStream] = useState(initialStream)
  const [error, setError] = useState('')
  async function save(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const saved = await action(()=>put('/runtime-settings?scope=environment', {...runtimePayload(value), stream}), '已更新环境配置运行参数', setError)
    if (saved) onClose()
  }
  return <Dialog title="编辑环境配置运行参数" onClose={onClose} busy={busy}>
    <form onSubmit={save}>
      <div className="modal-body model-configuration-form">
        <StreamMode stream={stream} onChange={setStream} disabled={busy}/>
        <RuntimeFields value={value} onChange={setValue} disabled={busy} required/>
        {error ? <p role="alert" className="error-inline">{error}</p> : null}
      </div>
      <footer><button type="button" className="secondary" onClick={onClose} disabled={busy}>取消</button>
        <button type="submit" className="primary" disabled={busy}>{busy ? '正在保存…' : '保存配置'}</button></footer>
    </form>
  </Dialog>
}

const hiddenHeader = '••••••••'

function parseHeaders(text: string, saved?: ModelConfiguration['headers']): Record<string, string | null> {
  const value = JSON.parse(text || '{}')
  if (!value || Array.isArray(value) || typeof value !== 'object' || Object.values(value).some(item => typeof item !== 'string')) {
    throw new Error('自定义 Header 必须是值为字符串的 JSON 对象。')
  }
  const masked = new Set(Object.entries(saved ?? {}).filter(([,v])=>v===null).map(([key])=>key.toLowerCase()))
  for (const key of Object.keys(value)) {
    if (!value[key].includes('•')) continue
    if (value[key] !== hiddenHeader || !masked.has(key.trim().toLowerCase())) {
      throw new Error('请保留完整掩码，或为新增、修改的 Header 填写完整的值。')
    }
    value[key] = null
  }
  return value
}

function parseRequestParameters(text:string): Record<string, unknown> {
  try {
    const value: unknown = JSON.parse(text.trim() || '{}')
    if (value && typeof value === 'object' && !Array.isArray(value)) return value as Record<string, unknown>
  } catch {
    // Report the field that needs correction instead of the parser's raw text.
  }
  throw new Error('自定义请求参数须为有效的 JSON 对象。')
}

function ModelConfigurationForm({purpose, first, configuration, defaults, onClose}: {
  purpose:ModelPurpose; first:boolean; configuration?:ModelConfiguration; defaults?:RuntimeSettings; onClose:()=>void
}) {
  const {busy, action, config} = useWorkspace()
  const diagnosis = purpose === 'diagnosis'
  const savedHeaders = useMemo(()=>configuration?.has_headers && configuration.headers
    ? JSON.stringify(configuration.headers, (_, item)=>item === null ? hiddenHeader : item, 2) : '', [configuration])
  const [value, setValue] = useState(()=>({name:configuration?.name ?? '', base_url:configuration?.base_url ?? '',
    model:configuration?.model ?? '', api_key:'', headers:savedHeaders, stream:configuration?.stream ?? false,
    request_parameters:Object.keys(configuration?.request_parameters ?? {}).length
      ? JSON.stringify(configuration?.request_parameters, null, 2) : ''}))
  const [runtime, setRuntime] = useState(()=>runtimeDraft(configuration?.runtime, defaults))
  const [makeDefault, setMakeDefault] = useState(configuration?.is_default ?? first)
  const [testing, setTesting] = useState(false)
  const [result, setResult] = useState<TestResult | null>(null)
  const [saveError, setSaveError] = useState('')
  const locked = busy || testing
  const connectionName=value.name.trim()||Array.from(value.model.trim()).slice(0,100).join('')
  const hasOverrides=configuration?.has_headers||!!Object.keys(configuration?.request_parameters??{}).length

  function change<K extends keyof typeof value>(field: K, next: typeof value[K]) {
    setValue(old => ({...old, [field]:next}))
    setResult(null)
    setSaveError('')
  }

  async function test(form: HTMLFormElement | null) {
    if (locked || (!configuration && !form?.reportValidity())) return
    setTesting(true)
    setResult(null)
    try {
      if (configuration) {
        await post(modelPath(purpose, `/${configuration.id}/test`), {stream:value.stream})
      } else {
        await post(modelPath(purpose, '/test'), {...value, name:connectionName, headers:parseHeaders(value.headers.trim()),
          request_parameters:parseRequestParameters(value.request_parameters)})
      }
      setResult({ok:true, message:'连接正常，模型已返回有效的 JSON 对象。'})
    } catch (error) {
      setResult({ok:false, message:error instanceof SyntaxError ? '自定义 Header 必须是有效的 JSON 对象。' : (error as Error).message})
    } finally {
      setTesting(false)
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (locked) return
    setSaveError('')
    const {headers, request_parameters, ...connection} = value
    const payload: Record<string, unknown> = {...connection, name:connectionName, make_default:makeDefault}
    try {
      const text = headers.trim()
      if (text && text !== savedHeaders) payload.headers = parseHeaders(text, configuration?.headers)
    } catch (error) {
      setSaveError(error instanceof SyntaxError ? '自定义 Header 必须是有效的 JSON 对象。' : (error as Error).message)
      return
    }
    try {
      payload.request_parameters = parseRequestParameters(request_parameters)
    } catch (error) {
      setSaveError((error as Error).message)
      return
    }
    if (diagnosis) payload.runtime = runtimePayload(runtime)
    const saved = await action(
      () => configuration ? put(modelPath(purpose, `/${configuration.id}`), payload) : post(modelPath(purpose), payload),
      configuration ? '已更新模型配置' : '已保存模型配置',
      setSaveError,
    )
    if (saved) onClose()
  }

  return <Dialog title={configuration ? '编辑模型配置' : '添加模型配置'} onClose={onClose} busy={locked}>
    <form onSubmit={save}>
      <div className="modal-body model-configuration-form">
        <label>接口地址<input required autoFocus type="url" maxLength={2048} value={value.base_url}
          placeholder="http://127.0.0.1:8317/v1" aria-describedby="model-base-help" disabled={locked}
          onChange={event=>change('base_url', event.target.value)}/></label>
        <p className="ws-help" id="model-base-help">使用兼容 OpenAI Chat Completions 的地址，保留服务路径。
          {config?.model_verify_ssl === false && /^https:\/\//i.test(value.base_url.trim()) ?
            '当前未校验 HTTPS 证书，请仅在可信网络中使用。' : null}</p>
        <label>模型标识<input required maxLength={200} value={value.model} disabled={locked}
          onChange={event=>change('model', event.target.value)}/></label>
        <label>配置名称<input maxLength={100} value={value.name} placeholder={connectionName||'留空使用模型标识'}
          disabled={locked} onChange={event=>change('name', event.target.value)}/></label>
        <StreamMode stream={value.stream} onChange={stream=>change('stream', stream)} disabled={locked}/>
        <label>API 密钥<input type="password" autoComplete="new-password" maxLength={4096}
          placeholder={configuration ? '留空保持原密钥' : '无需鉴权时留空'}
          value={value.api_key} disabled={locked} onChange={event=>change('api_key', event.target.value)}/></label>
        <details className="model-extra" open={!!hasOverrides}>
          <summary>自定义 Header 与请求参数{hasOverrides?'（已配置）':''}</summary>
          <label>自定义 Header<textarea rows={Math.min(8, Math.max(3, Object.keys(configuration?.headers ?? {}).length + 2))}
            value={value.headers} aria-describedby="model-headers-help" disabled={locked} spellCheck={false}
            placeholder={'{"X-API-Key":"your-key"}'} onChange={event=>change('headers', event.target.value)}/></label>
          <p className="ws-help" id="model-headers-help">
            {savedHeaders.includes(hiddenHeader) ? `${hiddenHeader} 表示已保存的敏感值，直接替换即可更新。` : null}
            {configuration ? '留空保留原 Header，填写 {} 可清空。' :
              '填写以字符串为值的 JSON 对象。普通字段编辑时可见，凭据请使用 Authorization 或 X-API-Key。'}
          </p>
          <label>自定义 JSON 请求参数<textarea rows={3} value={value.request_parameters} aria-describedby="model-request-parameters-help"
            disabled={locked} spellCheck={false} placeholder={'{"temperature": 0.2, "top_p": 0.9}'}
            onChange={event=>change('request_parameters', event.target.value)}/></label>
          <p className="ws-help" id="model-request-parameters-help">留空会清除已保存的请求参数。流式选项由「响应方式」管理。</p>
        </details>
        <label className="ws-check"><input type="checkbox" checked={makeDefault} disabled={locked}
          onChange={event=>setMakeDefault(event.target.checked)}/>{diagnosis ? '设为默认诊断模型' : '设为默认 Playground 模型'}</label>
        <div className="ws-actions model-form-test">
          <button type="button" className="secondary small" disabled={locked}
            onClick={event=>void test(event.currentTarget.form)}>
            {testing ? '正在测试…' : configuration ? '用所选响应方式测试已保存连接' : '测试连接'}
          </button>
        </div>
        {result ? <p role={result.ok ? 'status' : 'alert'} className={result.ok ? 'muted' : 'error-inline'}>{result.message}</p> : null}
        {diagnosis?<details className="model-extra"><summary>运行参数</summary>
          <RuntimeFields value={runtime} defaults={defaults} onChange={setRuntime} disabled={locked}/>
        </details>:null}
        {saveError ? <p role="alert" className="error-inline">{saveError}</p> : null}
      </div>
      <footer><button type="button" className="secondary" onClick={onClose} disabled={locked}>取消</button>
        <button type="submit" className="primary" disabled={locked}>{busy ? '正在保存…' : '保存配置'}</button></footer>
    </form>
  </Dialog>
}

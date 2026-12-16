import type {Trace} from '../../types'

// Previously imported traces can omit input_format. Only built-in sources have raw export routes.
export function traceSource({id,data}:Trace) {
  const {input_format,deepagent,otel,gdeclaw,adapter_source} = data
  const path = '/traces/'+id
  const format = input_format ?? (otel ? 'otel_genai' : deepagent ? 'deepagent' : gdeclaw ? 'gdeclaw' : 'messages')
  const download = gdeclaw ? path+'/gdeclaw'+(gdeclaw.archive ? '?archive=true' : '')
    : deepagent ? path+'/deepagent?download=true' : otel ? path+'/otel' : null
  return {
    format, download,
    hasCalls: !!(deepagent || otel || gdeclaw || adapter_source?.has_calls),
    hasConversation: !!(deepagent || otel || gdeclaw || adapter_source),
  }
}

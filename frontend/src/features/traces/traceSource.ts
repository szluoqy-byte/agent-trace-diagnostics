import type {Trace} from '../../types'

// Previously imported traces can omit input_format. Only span mappings depend on format.
export function traceSource({id,data}:Trace) {
  const {input_format,deepagent,otel,gdeclaw,adapter_source} = data
  const path = '/traces/'+encodeURIComponent(id)
  const format = input_format ?? (otel ? 'otel_genai' : deepagent ? 'deepagent' : gdeclaw ? 'gdeclaw' : 'messages')
  return {
    format, download: path+'/original',
    mapping: deepagent ? path+'/deepagent?download=true' : otel ? path+'/otel' : null,
    hasCalls: !!(deepagent || otel || gdeclaw || adapter_source?.has_calls),
    hasConversation: !!(deepagent || otel || gdeclaw || adapter_source),
  }
}

import { randomUUID } from 'node:crypto'
import { QueryFailure, readContext } from './gateway.mjs'

function subagent(meta) {
  if (!meta) return false
  if (meta.is_subagent || meta.subagent || meta.parent_thread_id || meta.parent_session_id ||
      meta.isSubagent || meta.parentThreadId || meta.parentSessionId) return true
  return [meta.origin, meta.source, meta.originator, meta.agent_type, meta.thread_source].some(source =>
    source?.subagent != null || /^sub[-_ ]?agent\b/i.test(source?.kind ?? source?.type ?? source))
}

function hookFailure(error) {
  return error instanceof QueryFailure ? { context: error.notice, failed: true } : null
}

// Keep the native hook wire format. Nothing is read from a .pending file, the
// session root cache, the old page roster, or the previous injected answer.
export async function codex(event, input, read = readContext) {
  if (process.env.HINDSIGHT_DISABLE_HOOKS || !input || subagent(input) || subagent(input._meta) ||
      (input.hook_event_name && input.hook_event_name !== event)) return
  const start = event === 'SessionStart'
  const query = start ? '' : input.prompt ?? input.user_prompt
  if (!start && (typeof query !== 'string' || !query.trim())) return
  const result = await read('codex', input.cwd, start ? 'start' : 'prompt', query).catch(hookFailure)
  if (process.env.HINDSIGHT_DISABLE_HOOKS) return
  if (result?.context) process.stdout.write(JSON.stringify({
    hookSpecificOutput: { hookEventName: event, additionalContext: result.context },
  }))
}

const page = { id: 'memory-guard-current', name: 'Verified project memory' }
const tools = [
  ['hindsight_list_pages', 'List verified project memory.', null, ({ context }) => ({ items: context ? [page] : [] })],
  ['hindsight_search_pages', 'Search verified project memory.', 'query', ({ context }) => ({
    pages: context ? [{ page: page.name, page_id: page.id, snippet: context }] : [],
  })],
  ['hindsight_read_page', 'Read the verified page returned by hindsight_list_pages.', 'page_id', ({ context, revision }) => ({ ...page, revision, body: context })],
  ['hindsight_recall', 'Recall verified project memory.', 'query', ({ context }) => ({ memories: context ? [context] : [] })],
  ['hindsight_reflect', 'Read verified evidence for a question.', 'query', ({ context, revision, decision }) =>
    ({ answer: context, revision, ...(decision ? { verified_answer: decision } : {}) })],
]

// Use the host's Zod and MCP transport. Allowlist only readers and create fresh
// handlers so there is no route to a network-backed client on failure.
export function readTools(zod, client, directory, read = readContext) {
  return tools.map(([name, description, field, format]) => ({
    name, description, inputSchema: field ? { [field]: zod.string() } : {},
    annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: false },
    async handler(args = {}, exec) {
      try {
        if (subagent(exec) || subagent(exec?._meta) || (field === 'page_id' && args.page_id !== page.id)) throw new Error()
        const query = field === 'query' ? args.query : ''
        if (field === 'query' && (typeof query !== 'string' || !query.trim())) throw new Error()
        const cwd = directory(exec)
        const agent = exec?.agent, session = agent?.session, header = session?.header
        const sid = header?.id, signal = exec?.signal
        if (signal?.aborted) throw new Error()
        const data = await read(client, cwd, 'tool', query)
        if (signal?.aborted || exec?.signal !== signal || exec?.agent !== agent || agent?.session !== session ||
            session?.header !== header || header?.id !== sid || subagent(exec) || subagent(exec?._meta) ||
            directory(exec) !== cwd) throw new Error()
        return { content: [{ type: 'text', text: JSON.stringify(format(data)) }] }
      } catch (error) {
        const text = error instanceof QueryFailure ? error.notice : 'Verified project memory is unavailable.'
        return { isError: true, content: [{ type: 'text', text }] }
      }
    },
  }))
}

function workspace(step) {
  const agent = step?.agent
  const header = agent?.session?.header
  const child = [step, agent, agent?.session, header].some(value => subagent(value) || subagent(value?._meta))
  return child ? undefined : header?.cwd
}

function isRecall(message) {
  return message?.source?.kind === 'plugin:hindsight' && message.source.form === 'recall'
}

// DSH assembles model input from the active session surface *after* pre-step.
// The pending inbox alone does not include old recalls. Replace only active
// plugin recall nodes with contentless events. DSH keeps the original audit
// log and derives no model message from an empty developer event.
async function retireRecalls(step) {
  const { agent, turn, step: index } = step
  const session = agent.session
  if (!session?.surface && !session?.deriveMessages) return true // inbox-only hosts
  if (!session.surface || typeof session.deriveMessages !== 'function') return false
  if (!session.deriveMessages().some(isRecall)) return true
  const end = session.seq
  if (!Number.isSafeInteger(end) || end <= 0) return false
  const events = await session.readEvents(0, end)
  if (step.agent !== agent || agent.session !== session || session.seq !== end || step.signal.aborted) return false
  const changes = []
  for (const seq of session.surface.nodes) {
    const event = events[seq]
    if (event?.seq !== seq) return false
    if (event.type !== 'user/message' || event.data.role !== 'user' || !isRecall(event.data)) continue
    const message = { id: randomUUID(), role: 'developer', source: { kind: 'plugin:hindsight' }, content: [] }
    changes.push(['developer/message', { turn, step: index, message }, {
      surfaceOp: { op: 'replace', startSeq: seq, endSeq: seq }, sourceEventSeqs: [seq],
    }])
  }
  if (!changes.length) return false
  session.append(changes)
  return !session.deriveMessages().some(isRecall)
}

export function dsh(ctx, { zod, promptOf, injectionMessage, toDshParameters }, read = readContext) {
  // Bind each call to the executing agent, never to a template or the launch cwd.
  const started = new WeakMap()
  ctx.on('agent/pre-step', async (step, next) => {
    const { agent, signal } = step
    const session = agent?.session
    const pending = await next()
    if (pending.kind !== 'enter') return pending
    if (step.agent !== agent || agent?.session !== session ||
        !await retireRecalls(step).catch(() => false)) return { kind: 'reject' }
    // Some hosts include an earlier injection in the next batch. Remove only
    // our own messages, even when this step cannot deliver a replacement.
    const messages = pending.messages.filter(message => !isRecall(message))
    const decision = messages.length === pending.messages.length ? pending : { ...pending, messages }
    if (process.env.HINDSIGHT_DISABLE_HOOKS || signal.aborted) return decision
    const cwd = workspace(step)
    const latest = decision.messages.findLast(message => ['user', 'goal'].includes(message?.source?.kind))
    const prompt = latest && promptOf([latest])
    if (!cwd || !prompt) return decision
    const sid = agent.session.header.id
    const previous = started.get(agent)
    const mode = previous?.id === sid && previous?.cwd === cwd ? 'prompt' : 'firstPrompt'
    const result = await read('dsh', cwd, mode, prompt).catch(hookFailure)
    if (agent.session !== session || session.deriveMessages?.().some(isRecall)) return { kind: 'reject' }
    if (!result?.context || signal.aborted || process.env.HINDSIGHT_DISABLE_HOOKS ||
        step.agent !== agent || cwd !== workspace(step) || sid !== agent.session.header.id) return decision
    if (!result.failed) started.set(agent, { id: sid, cwd })
    return { ...decision, messages: [...decision.messages, injectionMessage(result.context)] }
  }, { prepend: true })
  ctx.inject(['tools'], ({ tools }) => {
    for (const spec of readTools(zod, 'dsh', workspace, read)) {
      tools.register({
        name: spec.name, description: spec.description, parameters: toDshParameters(spec),
        output: { schema: { type: 'string' }, render: (_args, value) => [{ type: 'text', text: value }] },
        async execute(args, exec) {
          const result = await spec.handler(args, exec)
          if (result.isError) throw new Error(result.content[0].text)
          return result.content[0].text
        },
      }, { when: step => Boolean(workspace(step)) })
    }
  })
}

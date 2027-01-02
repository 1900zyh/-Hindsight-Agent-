import { createHash, randomUUID } from 'node:crypto'
import { writeFileSync } from 'node:fs'
import { isDeepStrictEqual } from 'node:util'
import { taskPrompt, taskProjectionContext } from './dsh_task_projection.mjs'
import { basename, dirname, join } from 'node:path'
import { localPath } from './identity.mjs'
import { codexBinding, QueryFailure, readContext } from './gateway.mjs'

function subagent(meta) {
  if (!meta) return false
  if (meta.is_subagent || meta.subagent || meta.parent_thread_id || meta.parent_session_id ||
      meta.isSubagent || meta.parentThreadId || meta.parentSessionId || meta.parentSession) return true
  return [meta.origin, meta.source, meta.originator, meta.agent_type, meta.thread_source].some(source =>
    source?.subagent != null || /^sub[-_ ]?agent\b/i.test(source?.kind ?? source?.type ?? source))
}

function hookFailure(error) {
  return error instanceof QueryFailure ? { context: error.notice, failed: true } : null
}

const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/
const digest = text => createHash('sha256').update(text, 'utf8').digest('hex')
const codexNativeChild = value => value && ['agent_id', 'agent_type'].some(key => value[key] !== undefined)

function submitReference(input, query, marker, file) {
  const { session_id: thread, turn_id: turn, cwd } = input
  if (!/^<memory-guard:codex:v1:[0-9a-f]{32}:[0-9a-f]{32}>$/.test(marker) || !file ||
      typeof thread !== 'string' || typeof turn !== 'string' || !uuid.test(thread) || !uuid.test(turn) ||
      input.hook_event_name !== 'UserPromptSubmit') return
  const { home, binding } = codexBinding(cwd)
  const name = basename(file)
  if (localPath(dirname(file)) !== home || !/^[a-zA-Z0-9_-][a-zA-Z0-9._-]*$/.test(name)) return
  // Only the private host directory receives the receipt. Never follow or
  // overwrite a previous turn's receipt, or save the prompt or evidence here.
  writeFileSync(join(home, name), JSON.stringify({ thread, turn, binding,
    promptDigest: digest(query), cwdDigest: digest(cwd) }), { flag: 'wx', mode: 0o600 })
  return { context: marker }
}

// Keep the native hook wire format. Nothing is read from a .pending file, the
// session root cache, the old page roster, or the previous injected answer.
export async function codex(event, input, read = readContext) {
  // The reviewed native hook schema marks child calls with these optional
  // fields. An unfamiliar child role cannot acquire the parent read path.
  if (codexNativeChild(input) || codexNativeChild(input?._meta)) return
  if (process.env.HINDSIGHT_DISABLE_HOOKS || !input || subagent(input) || subagent(input._meta) ||
      (input.hook_event_name && input.hook_event_name !== event)) return
  const start = event === 'SessionStart'
  const query = start ? '' : input.prompt ?? input.user_prompt
  if (!start && (typeof query !== 'string' || !query.trim())) return
  const { MEMORY_GUARD_CODEX_REFERENCE: marker, MEMORY_GUARD_CODEX_RECEIPT: file,
    MEMORY_GUARD_CODEX_EXPECTED: expected } = process.env
  let result
  if (marker !== undefined || file !== undefined) {
    if (event !== 'UserPromptSubmit' || expected !== undefined) return
    try { result = submitReference(input, query, marker, file) } catch { return }
  } else if (expected !== undefined) {
    if (event !== 'UserPromptSubmit' || !/^[0-9a-f]{64}$/.test(expected)) return
    result = await read('codex', input.cwd, 'prompt', query, undefined, { expected }).catch(hookFailure)
  } else {
    result = await read('codex', input.cwd, start ? 'start' : 'prompt', query).catch(hookFailure)
  }
  if (process.env.HINDSIGHT_DISABLE_HOOKS || codexNativeChild(input) || codexNativeChild(input?._meta) ||
      subagent(input) || subagent(input?._meta)) return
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
        if (client === 'codex' && (codexNativeChild(exec) || codexNativeChild(exec?._meta))) throw new Error()
        if (subagent(exec) || subagent(exec?._meta) || (field === 'page_id' && args.page_id !== page.id)) throw new Error()
        const query = field === 'query' ? args.query : ''
        if (field === 'query' && (typeof query !== 'string' || !query.trim())) throw new Error()
        const cwd = directory(exec)
        const agent = exec?.agent, session = agent?.session, header = session?.header
        const sid = header?.id, signal = exec?.signal
        if (signal?.aborted) throw new Error()
        const data = await read(client, cwd, 'tool', query, read === readContext ? undefined : exec)
        if (signal?.aborted || exec?.signal !== signal || exec?.agent !== agent || agent?.session !== session ||
            session?.header !== header || header?.id !== sid || subagent(exec) || subagent(exec?._meta) ||
            directory(exec) !== cwd || client === 'codex' && (codexNativeChild(exec) || codexNativeChild(exec?._meta))) throw new Error()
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

function isTaskRecall(message) {
  return message?.source?.kind === 'plugin:memory-guard-task' && message.source.form === 'task-view'
}
const isProducedRecall = message => isRecall(message) || isTaskRecall(message)

function isRecall(message) {
  return message?.source?.kind === 'plugin:hindsight' && message.source.form === 'recall'
}

// DSH assembles model input from the active session surface *after* pre-step.
// The pending inbox alone does not include old recalls. Replace only active
// plugin recall nodes with a fixed, producer-owned retirement notice. DSH
// keeps the original audit log. A user/message replacement has no step
// lifecycle coordinates, so it remains legal before the next step opens.
async function retireRecalls(step) {
  const { agent } = step
  const session = agent.session
  if (!session?.surface && !session?.deriveMessages) return true // inbox-only hosts
  if (!session.surface || typeof session.deriveMessages !== 'function') return false
  const count = session.deriveMessages().filter(isProducedRecall).length
  if (!count) return true
  const end = session.seq
  if (!Number.isSafeInteger(end) || end <= 0) return false
  // The active surface can be sparse or reordered after a replacement. Work
  // backwards from the latest step without copying the full audit log.
  const nodes = session.surface.nodes
  const changes = []
  for (let i = nodes.length - 1; i >= 0 && changes.length < count; i--) {
    const seq = nodes[i]
    if (!Number.isSafeInteger(seq) || seq < 0 || seq >= end) return false
    const [event] = await session.readEvents(seq, seq + 1)
    if (step.agent !== agent || agent.session !== session || session.seq !== end || step.signal.aborted) return false
    if (event?.seq !== seq) return false
    if (event.type !== 'user/message' || event.data.role !== 'user' || !isProducedRecall(event.data)) continue
    const message = { id: randomUUID(), role: 'user',
      source: isTaskRecall(event.data) ? { kind: 'plugin:memory-guard-task', form: 'retired-task-view' } : { kind: 'plugin:hindsight', form: 'retired-recall' },
      content: [{ type: 'text', text: isTaskRecall(event.data) ? '此前任务上下文已停用。' : '此前召回上下文已停用。' }] }
    changes.push(['user/message', message, {
      surfaceOp: { op: 'replace', startSeq: seq, endSeq: seq }, sourceEventSeqs: [seq],
    }])
  }
  if (changes.length !== count) return false
  session.append(changes.reverse())
  return !session.deriveMessages().some(isProducedRecall)
}

// Startup-owned cleanup shares the active-surface retirement rule. The caller
// serializes this operation through the actual agent maintenance API.
export async function retireDshRecalls(agent, { signal } = {}) {
  if (!agent?.session || signal?.aborted !== false) return false
  return retireRecalls({ agent, signal })
}

export function dsh(ctx, { zod, promptOf, injectionMessage, toDshParameters, taskProjection }, read = readContext) {
  // Bind each call to the executing agent, never to a template or the launch cwd.
  const started = new WeakMap()
  // The SDK gives each turn its own abort signal. Retain only the query for
  // the immediately following step, never a lookup result or a failure notice.
  const queries = new WeakMap()
  const taskQueries = new WeakMap()
  ctx.on('agent/pre-step', async (step, next) => {
    const { agent, signal, turn, step: index } = step
    const session = agent?.session
    const sid = session?.header?.id
    const cwd = workspace(step)
    const prior = queries.get(signal)
    queries.delete(signal)
    const priorTask = taskQueries.get(signal)
    taskQueries.delete(signal)
    const sameScope = () => step.agent === agent && agent?.session === session && session?.header?.id === sid &&
      step.signal === signal && step.turn === turn && step.step === index && workspace(step) === cwd
    // Downstream pre-step hooks may summarize the surface inside next().
    if (!await retireRecalls(step).catch(() => false) || !sameScope()) return { kind: 'reject' }
    const pending = await next()
    if (pending.kind !== 'enter') return pending
    if (!sameScope() || session?.deriveMessages?.().some(isProducedRecall)) return { kind: 'reject' }
    // Some hosts include an earlier injection in the next batch. Remove only
    // our own messages, even when this step cannot deliver a replacement.
    const messages = pending.messages.filter(message => !isProducedRecall(message))
    const decision = messages.length === pending.messages.length ? pending : { ...pending, messages }
    if (!cwd || process.env.HINDSIGHT_DISABLE_HOOKS || signal.aborted) return decision
    const latest = decision.messages.findLast(message => ['user', 'goal'].includes(message?.source?.kind))
    const continuation = prior && prior.agent === agent && prior.session === session && prior.sid === sid &&
      prior.cwd === cwd && prior.turn === turn && prior.index + 1 === index
    const taskContinuation = !latest && priorTask && priorTask.agent === agent && priorTask.session === session &&
      priorTask.sid === sid && priorTask.cwd === cwd && priorTask.turn === turn && priorTask.index + 1 === index
    const taskMessage = latest ?? (taskContinuation ? priorTask.message : undefined)
    const prompt = latest ? promptOf([latest]) : continuation && prior.prompt || taskContinuation && promptOf([taskMessage])
    if (!prompt) return decision
    const previous = started.get(agent)
    const mode = previous?.session === session && previous?.id === sid && previous?.cwd === cwd ? 'prompt' : 'firstPrompt'
    const binding = { expected: latest ? undefined : prior?.binding }
    const result = await read('dsh', cwd, mode, prompt, read === readContext ? undefined : step, binding).catch(hookFailure)
    if (!sameScope() || session.deriveMessages?.().some(isProducedRecall)) return { kind: 'reject' }
    if (signal.aborted || process.env.HINDSIGHT_DISABLE_HOOKS) return decision
    if (sid && Number.isSafeInteger(turn) && turn > 0 && Number.isSafeInteger(index) && index > 0 &&
        result && binding.verified) {
      queries.set(signal, { agent, session, sid, cwd, turn, index, prompt, binding: binding.verified })
    }
    let task
    // Only an actual current SDK user message can enter task routing.
    const taskText = taskMessage?.source?.kind === 'user' && taskMessage.content?.every(p => p?.type === 'text')
      ? taskMessage.content.map(p => p.text).join('\n') : null
    if (taskProjection !== undefined && typeof taskProjection !== 'function') return { kind: 'reject' }
    if (taskProjection && taskPrompt(taskText)) {
      try { task = structuredClone(await taskProjection(step, taskMessage)) } catch { return { kind: 'reject' } }
      if (!sameScope() || signal.aborted || process.env.HINDSIGHT_DISABLE_HOOKS) return { kind: 'reject' }
    }
    const additions = []
    if (result?.context) {
      if (!result.failed) started.set(agent, { session, id: sid, cwd })
      additions.push(injectionMessage(result.context))
    }
    if (task) {
      let content
      try {
        content = taskProjectionContext(task)
        const confirmed = await taskProjection(step, taskMessage)
        if (!isDeepStrictEqual(task, confirmed) || !sameScope() || signal.aborted || process.env.HINDSIGHT_DISABLE_HOOKS || session.deriveMessages?.().some(isProducedRecall))
          return { kind: 'reject' }
      } catch { return { kind: 'reject' } }
      additions.push({ ...injectionMessage(content), source: { kind: 'plugin:memory-guard-task', form: 'task-view' } })
      taskQueries.set(signal, { agent, session, sid, cwd, turn, index, message: taskMessage })
    }
    if (!sameScope() || signal.aborted || process.env.HINDSIGHT_DISABLE_HOOKS) return { kind: 'reject' }
    return additions.length ? { ...decision, messages: [...decision.messages, ...additions] } : decision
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

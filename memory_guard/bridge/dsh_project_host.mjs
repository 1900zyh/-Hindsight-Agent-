// Startup-owned composition for an existing Cordis Context and controller.
// Every path, environment, project and policy comes from the trusted caller.
// No Context, agent, owner principal, model or configuration is discovered.
import { randomUUID } from 'node:crypto'
import { isAbsolute } from 'node:path'
import { createProjectWorker } from './project_worker.mjs'

const original = value => value?.[Symbol.for('cordis.original')] ?? value
const required = value => typeof value === 'string' && value.trim() === value && value.length > 0
const synchronous = callback => {
  const value = callback()
  if (value && typeof value.then === 'function') {
    Promise.resolve(value).catch(() => {})
    throw new TypeError('Expected synchronous startup policy')
  }
  return value
}
const json = value => JSON.parse(JSON.stringify(value))
const readOperations = new Set(['context', 'revision'])

// Policy callbacks receive the same frozen session binding as their final
// argument. isCurrent(binding) checks the real host registry and controller.
export function createDshProjectHost({ projects, readPlugin, identity, isPrimary, isCurrent,
  isAuthorized, isReadAuthorized, reviewOriginal, onFailure = () => {}, onLoaded = () => {} }) {
  if (!Array.isArray(projects) || !projects.length || !readPlugin ||
      [identity, isPrimary, isCurrent, isAuthorized, isReadAuthorized, reviewOriginal, onFailure, onLoaded]
        .some(value => typeof value !== 'function')) throw new TypeError('Expected explicit startup host policies')
  const entries = projects.map(value => {
    if (!value || ['project', 'bank', 'scopeStamp', 'cwd'].some(key => !required(value[key])) ||
        !isAbsolute(value.cwd) || !value.worker || !value.worker.env ||
        ['pythonExecutable', 'workerFile', 'bootstrap', 'cwd'].some(key => !required(value.worker[key]) || !isAbsolute(value.worker[key])) ||
        Object.values(value.worker.env).some(item => typeof item !== 'string') ||
        'authorizeRequest' in value.worker || 'binding' in value.worker) throw new TypeError('Expected fixed project startup options')
    const entry = Object.freeze({ project: value.project, bank: value.bank, scopeStamp: value.scopeStamp, cwd: value.cwd,
      worker: Object.freeze({ ...value.worker, env: Object.freeze({ ...value.worker.env }), options: json(value.worker.options ?? {}) }) })
    if (synchronous(() => identity('dsh', entry.project, entry.cwd)) !== entry.scopeStamp) throw new Error('Project identity unavailable')
    return entry
  })
  if (new Set(entries.map(value => value.cwd)).size !== entries.length ||
      new Set(entries.map(value => value.project)).size !== entries.length) throw new TypeError('Expected unique project startup bindings')
  const workers = new Map(), grants = new Set(), byChannel = new Map()
  let closed = false, closing, channelSequence = 0
  const report = code => { try { synchronous(() => onFailure(code)) } catch {} }
  function localCurrent(grant) {
    const { agent, session, header, sessionId, cwd } = grant.binding
    return !closed && !grant.closed && grants.has(grant) && agent.session === session && session.header === header &&
      agent.id === sessionId && header.id === sessionId && header.cwd === cwd && !header.parentSession &&
      !grant.signal?.aborted
  }
  function current(grant) {
    if (!localCurrent(grant)) return false
    const binding = grant.binding
    try {
      return synchronous(() => identity('dsh', binding.project, binding.cwd)) === binding.scopeStamp &&
        synchronous(() => isCurrent(binding)) === true &&
        synchronous(() => isPrimary(binding.agent, { source: binding.source })) === true && localCurrent(grant)
    } catch { return false }
  }
  function check(grant, signal) {
    signal?.throwIfAborted()
    if (!current(grant)) throw new Error('Startup session permission unavailable')
  }
  function admissionCurrent(grant, admission) {
    if (!current(grant) || !admission || admission.session_id !== grant.binding.sessionId ||
        admission.scope_identity !== grant.binding.scopeStamp || admission.owner !== true || admission.primary_session !== true) return false
    return current(grant)
  }
  function authorized(grant, admission) {
    if (!admissionCurrent(grant, admission)) return false
    try { return synchronous(() => isAuthorized(admission, grant.binding)) === true && admissionCurrent(grant, admission) } catch { return false }
  }
  const operationAuthorized = (grant, operation, admission) => operation === 'excluded'
    ? admissionCurrent(grant, admission) : authorized(grant, admission)
  function readAuthorized(grant, execution) {
    const matches = () => original(execution?.agent) === original(grant.binding.agent) &&
      execution?.session === grant.binding.session && original(execution?.call?.agent) === original(grant.binding.agent)
    if (!current(grant) || !matches()) return false
    try { return synchronous(() => isReadAuthorized(execution, grant.binding)) === true && current(grant) && matches() } catch { return false }
  }
  function closeGrant(grant) {
    if (grant.closed) return
    grant.closed = true
    grants.delete(grant); byChannel.delete(grant.channel)
    if (grant.worker) {
      grant.worker.closeChannel(grant.channel)
      for (const descriptor of grant.pairs.values()) grant.worker.discardPair(grant.channel, descriptor.token)
    }
    grant.pairs.clear()
  }
  function workerFor(entry) {
    let row = workers.get(entry)
    if (row) return row
    const worker = createProjectWorker({ ...entry.worker,
      binding: { client: 'dsh', project: entry.project, bank: entry.bank, scope_identity: entry.scopeStamp },
      onFailure: report,
      authorizeRequest({ operation, payload, channel }) {
        const grant = byChannel.get(channel)
        if (!grant || grant.entry !== entry || !current(grant)) return false
        if (operation === 'read') {
          const descriptor = [...grant.pairs.values()].find(value => value.token === payload.pair)
          return Boolean(descriptor && !descriptor.signal?.aborted &&
            payload.scope?.client === 'dsh' && payload.scope?.project === entry.project &&
            readAuthorized(grant, descriptor.execution))
        }
        return !payload.admission || operationAuthorized(grant, operation, payload.admission)
      } })
    row = { worker, started: null }
    workers.set(entry, row)
    row.started = worker.start()
    void row.started.catch(() => {})
    return row
  }
  async function openSession({ agent, controller, source, signal } = {}) {
    signal?.throwIfAborted()
    const session = agent?.session, header = session?.header
    const entry = entries.find(value => value.cwd === header?.cwd)
    if (closed || !entry || !controller || !required(agent?.id) || header.id !== agent.id ||
        [...grants].some(value => original(value.binding.agent) === original(agent))) throw new Error('Startup session binding unavailable')
    const binding = Object.freeze({ agent, session, header, controller, sessionId: agent.id,
      project: entry.project, bank: entry.bank, cwd: entry.cwd, scopeStamp: entry.scopeStamp, source })
    const grant = { binding, entry, signal, closed: false, channel: ++channelSequence, worker: null, pairs: new Map(), retiredPairs: new WeakSet() }
    if (!Number.isSafeInteger(grant.channel)) throw new Error('Startup channel exhausted')
    grants.add(grant); byChannel.set(grant.channel, grant)
    try {
      check(grant, signal)
      const row = workerFor(entry)
      grant.worker = row.worker
      await row.started
      check(grant, signal)
      row.worker.openChannel(grant.channel)
      const capability = { project: entry.project, cwd: entry.cwd, scopeStamp: entry.scopeStamp, identity,
        isAuthorized: admission => authorized(grant, admission),
        isReadAuthorized: execution => readAuthorized(grant, execution),
        reviewOriginal(value) {
          check(grant)
          const result = synchronous(() => reviewOriginal(value, binding))
          check(grant)
          return result
        },
        async request(operation, payload, { signal: requestSignal } = {}) {
          check(grant, requestSignal)
          if (operation === 'read' || payload?.admission && !operationAuthorized(grant, operation, payload.admission)) throw new Error('Startup request permission unavailable')
          const result = await grant.worker.request(operation, payload, { signal: requestSignal, channel: grant.channel })
          check(grant, requestSignal)
          if (payload?.admission && !operationAuthorized(grant, operation, payload.admission)) throw new Error('Startup request permission changed')
          return result
        },
        async read(scope, operation, query, { signal: readSignal, pair, call } = {}) {
          check(grant, readSignal)
          const execution = Object.freeze({ agent, session, call })
          if (!scope || scope.client !== 'dsh' || scope.project !== entry.project || !readOperations.has(operation) ||
              !pair || typeof pair !== 'object' || grant.retiredPairs.has(pair) || !readAuthorized(grant, execution)) throw new Error('Startup read permission unavailable')
          if (operation === 'context') {
            if (grant.pairs.size || grant.pairs.has(pair)) throw new Error('Startup read pair already active')
            const descriptor = { token: randomUUID(), execution, signal: readSignal }
            grant.pairs.set(pair, descriptor)
            try { grant.worker.registerPair(grant.channel, descriptor.token) }
            catch (error) { grant.pairs.delete(pair); grant.worker.discardPair(grant.channel, descriptor.token); throw error }
          }
          const descriptor = grant.pairs.get(pair)
          if (!descriptor || descriptor.execution.call !== call || descriptor.signal !== readSignal || descriptor.signal?.aborted) throw new Error('Startup read pair unavailable')
          const result = await grant.worker.request('read', { scope, operation, query: query ?? '', pair: descriptor.token },
            { signal: readSignal, channel: grant.channel })
          check(grant, readSignal)
          if (grant.pairs.get(pair) !== descriptor || !readAuthorized(grant, execution)) throw new Error('Startup read permission changed')
          return result
        },
        onPairClosed({ pair } = {}) {
          if (!pair || typeof pair !== 'object') return
          grant.retiredPairs.add(pair)
          const descriptor = grant.pairs.get(pair)
          if (!descriptor) return
          grant.pairs.delete(pair); grant.worker.discardPair(grant.channel, descriptor.token)
        },
        close() { closeGrant(grant) },
      }
      return Object.freeze(capability)
    } catch (error) { closeGrant(grant); throw error }
  }
  function close() {
    if (closing) return closing
    closed = true
    for (const grant of [...grants]) closeGrant(grant)
    closing = (async () => {
      const outcomes = await Promise.allSettled([...workers.values()].map(row => row.worker.close()))
      if (outcomes.some(value => value.status === 'rejected')) throw new Error('Startup project worker cleanup unconfirmed')
    })()
    return closing
  }
  return Object.freeze({ readPlugin,
    isPrimary(agent, details) {
      if (closed || !entries.some(value => value.cwd === agent?.session?.header?.cwd)) return false
      return synchronous(() => isPrimary(agent, details)) === true && !closed
    }, openSession, onFailure: report, onLoaded, close,
    status: () => Object.freeze({ closed, sessions: grants.size, pendingReadPairs: [...grants].reduce((sum, grant) => sum + grant.pairs.size, 0),
      workers: [...workers].map(([entry, row]) => Object.freeze({ project: entry.project, ...row.worker.status() })) }),
  })
}

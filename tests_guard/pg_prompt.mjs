// Time only the staged prompt path. serve() has already initialized the plugin.
import { performance } from 'node:perf_hooks'
import { readSession, serve } from './pg_client_host.mjs'

await serve(async ({ id, query }) => {
  const start = performance.now()
  // Never use SessionStart for a timed query. DSH reuses its live agent and
  // gets the previous injection back in the next batch of messages.
  const { hook } = await readSession({ phase: 'prompt', session: 'same' }, query)
  return { id, ms: performance.now() - start, context: hook.context }
})

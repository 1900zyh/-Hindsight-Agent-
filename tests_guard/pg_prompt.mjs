// serve() has initialized the plugin and optional in-memory SDK session.
import { performance } from 'node:perf_hooks'
import { readSession, serve } from './pg_client_host.mjs'

const sdkRoot = process.argv[7]

await serve(async ({ id, query }) => {
  const start = performance.now()
  // Never use SessionStart for a timed query. The SDK uses the full transcript,
  // while the hook-only control includes its last injection in the next batch.
  const { hook } = await readSession({ phase: id, session: 'same' }, query)
  if (sdkRoot) return { ...hook, id }
  return { id, ms: performance.now() - start, context: hook.context }
}, { sdkRoot })

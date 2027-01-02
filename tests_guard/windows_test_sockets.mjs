// Explicit process-local Windows test mode, captured before fixture env reset.
import { join, resolve } from 'node:path'
const selected = process.env.MEMORY_GUARD_TEST_SOCKETPAIR === 'bounded-v1'
export function testSocketEnv(env) {
  return selected ? { ...env, MEMORY_GUARD_TEST_SOCKETPAIR: 'bounded-v1' } : env
}
export function testWorkerFile(repository, original = join(repository, 'memory_guard/dsh_worker.py')) {
  return selected && resolve(original) === resolve(repository, 'memory_guard/dsh_worker.py')
    ? join(repository, 'tests_guard/bounded_worker.py') : original
}

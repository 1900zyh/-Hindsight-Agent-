import assert from 'node:assert/strict'
import { test } from 'node:test'
import { spawnSync } from 'node:child_process'
const moduleUrl = new URL('./windows_test_sockets.mjs', import.meta.url).href
function exercise(mode) {
  const env = { ...process.env }
  delete env.MEMORY_GUARD_TEST_SOCKETPAIR
  if (mode) env.MEMORY_GUARD_TEST_SOCKETPAIR = mode
  const program = `import {testSocketEnv,testWorkerFile} from ${JSON.stringify(moduleUrl)};
    const env={PATH:'fixed'}; const result=testSocketEnv(env);
    console.log(JSON.stringify({same:result===env,env:result,
      worker:testWorkerFile('C:/test-repo'),override:testWorkerFile('C:/test-repo','C:/custom/worker.py')}))`
  const run = spawnSync(process.execPath, ['--input-type=module', '-e', program], {env,encoding:'utf8',timeout:5000,windowsHide:true})
  assert.equal(run.status,0,run.stderr)
  return JSON.parse(run.stdout)
}
test('test socket mode defaults preserve environment and product worker',()=>{
  const value=exercise()
  assert.equal(value.same,true)
  assert.deepEqual(value.env,{PATH:'fixed'})
  assert.ok(value.worker.replaceAll(String.fromCharCode(92),'/').endsWith('memory_guard/dsh_worker.py'))
})
test('explicit bounded mode only selects test wrapper and preserves overrides',()=>{
  const value=exercise('bounded-v1')
  assert.equal(value.same,false)
  assert.equal(value.env.MEMORY_GUARD_TEST_SOCKETPAIR,'bounded-v1')
  assert.ok(value.worker.replaceAll(String.fromCharCode(92),'/').endsWith('tests_guard/bounded_worker.py'))
  assert.equal(value.override,'C:/custom/worker.py')
})
test('unknown mode preserves default test behavior',()=>{
  const value=exercise('unrecognized')
  assert.equal(value.same,true)
  assert.ok(value.worker.replaceAll(String.fromCharCode(92),'/').endsWith('memory_guard/dsh_worker.py'))
})

import assert from 'node:assert/strict'
import test from 'node:test'
import { taskProjectionContext } from '../memory_guard/bridge/dsh_task_projection.mjs'

const projection = observation => ({status:'track',execute:false,revision:'a'.repeat(64),
  input:{session:'owner',turn:'turn',source:'message'},
  view:{任务:'track',允许执行:false,检查点:[{task_id:'UI-4',title:'界面校验'}],运行观察:observation}})
test('current running observation explicitly separates this request from prior execution', () => {
  const value=taskProjectionContext(projection({status:'running',source:'current_host_probe',new_execution:false}))
  assert.match(value,/不表示此前从未启动/)
  assert.match(value,/不可重复启动/)
  assert.match(value,/current_host_probe/)
})
test('unknown run observation remains available without inventing process evidence', () => {
  assert.doesNotThrow(()=>taskProjectionContext(projection({status:'unknown',new_execution:false})))
})
test('invalid or action-bearing run observations are rejected', () => {
  for (const observation of [null,{}, {status:'running',source:'stored',new_execution:false},
    {status:'running',source:'current_host_probe',new_execution:true},
    {status:'running',source:'current_host_probe',new_execution:false,command:'private'},
    {status:'unknown',source:'current_host_probe',new_execution:false},
    {status:'result_available',source:'current_host_probe',new_execution:false}])
    assert.throws(()=>taskProjectionContext(projection(observation)))
})

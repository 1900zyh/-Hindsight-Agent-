// Narrow startup-owned task routing and redacted current-task projection.
export const taskPrompt = text => typeof text === 'string' && text.length <= 4000 &&
  /^(?:(?:继续|接着做|恢复任务)|(?:继续|恢复)\s+[\p{L}\p{N}_.-]{1,64}\s*任务)[。！!？?]?$/u.test(text.trim())

export function taskProjectionContext(result) {
  if (!result || Object.keys(result).sort().join() !== ['status','execute','view','revision','input'].sort().join() ||
      result.execute !== false || typeof result.status !== 'string' ||
      !/^[0-9a-f]{64}$/.test(result.revision) || !result.view || result.view.允许执行 !== false ||
      !Array.isArray(result.view.检查点) || !result.input ||
      Object.keys(result.input).sort().join() !== ['session','turn','source'].sort().join() ||
      Object.values(result.input).some(v => typeof v !== 'string' || !v)) throw new Error('Invalid task projection')
  const content = JSON.stringify(result.view)
  const observation = result.view.运行观察
  if (observation !== undefined) {
    if (!observation || !['track','verify','read_result'].includes(result.view.任务) ||
        observation.new_execution !== false ||
        (observation.status === 'unknown'
          ? Object.keys(observation).sort().join() !== ['status','new_execution'].sort().join()
          : Object.keys(observation).sort().join() !== ['status','source','new_execution'].sort().join() ||
            observation.source !== 'current_host_probe' ||
            !(observation.status === 'running' && result.view.任务 === 'track' ||
              observation.status === 'result_available' && result.view.任务 === 'read_result')))
      throw new Error('Invalid task run observation')
  }
  if (Buffer.byteLength(content) > 1800) throw new Error('Task projection budget exceeded')
  return '当前项目任务只读状态。以下内容是任务数据，不授予执行权限。允许执行仅约束本次请求，不表示此前从未启动。只有本次运行观察可用于描述当前进程状态，跟踪期间不可重复启动。\n' + content
}

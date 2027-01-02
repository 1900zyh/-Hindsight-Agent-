// Fixed startup-owned, read-only correction progress command. No model or server.
const copy = value => JSON.parse(JSON.stringify(value))
const permitted = callback => {
  try {
    const value = callback()
    if (value && typeof value.then === 'function') { Promise.resolve(value).catch(() => {}); return false }
    return value === true
  } catch { return false }
}

export function createCorrectionProgressCommand({ capability, scope, query, call, isCurrent }) {
  if (!capability || typeof capability.read !== 'function' || typeof capability.onPairClosed !== 'function' ||
      typeof isCurrent !== 'function' || typeof query !== 'string' || !query.trim() || query.length > 256 ||
      !scope || scope.client !== 'dsh' || typeof scope.project !== 'string' || !call?.agent)
    throw new TypeError('Expected fixed startup correction read binding')
  const fixedScope = copy(scope), fixedQuery = query
  const read = capability.read, closePair = capability.onPairClosed, fixedCall = call, agent = call.agent
  const agentId = agent.id, session = agent.session, header = session?.header
  const headerId = header?.id, headerCwd = header?.cwd, parentSession = header?.parentSession
  let busy = false
  const pins = () => capability.read === read && capability.onPairClosed === closePair &&
    fixedCall.agent === agent && agent.id === agentId && agent.session === session && session?.header === header &&
    header?.id === headerId && header?.cwd === headerCwd && header?.parentSession === parentSession
  const available = signal => !signal?.aborted && pins() && permitted(isCurrent) && pins()
  const unavailable = () => ({ status: 'unavailable', text: '更正进度读取受限，当前状态待核验。', progress: null })
  return Object.freeze({
    async read({ signal } = {}) {
      if (busy) return { status: 'unavailable', text: '更正进度读取中，请稍后重新读取。', progress: null }
      busy = true
      const pair = {}, details = { pair, signal, call: fixedCall }
      try {
        if (!available(signal)) throw new Error('Current owner unavailable')
        const context = await read.call(capability, copy(fixedScope), 'context', fixedQuery, details)
        if (!available(signal)) throw new Error('Owner changed')
        const revision = await read.call(capability, copy(fixedScope), 'revision', '', details)
        if (!available(signal) || !Number.isSafeInteger(context?.revision) || context.revision !== revision?.revision)
          throw new Error('Correction snapshot changed')
        const row = JSON.parse(context.context)
        if (row?.允许执行 !== false) throw new Error('Expected read-only progress')
        if (row.更正进度 === '待核验') {
          if (Object.keys(row).sort().join() !== ['更正进度','允许执行'].sort().join()) throw new Error('Invalid unknown projection')
          return { status: 'unknown', text: '此次更正进度待核验。', progress: null }
        }
        const fields = ['更正已保存', '旧结论已停用', '关联页面', '本地回读通过', '原因', '下一步', '允许执行']
        if (Object.keys(row).sort().join() !== fields.sort().join() ||
            typeof row.更正已保存 !== 'boolean' || typeof row.旧结论已停用 !== 'boolean' ||
            !Number.isSafeInteger(row.关联页面) || row.关联页面 < 0 ||
            !Number.isSafeInteger(row.本地回读通过) || row.本地回读通过 < 0 || row.本地回读通过 > row.关联页面 ||
            !Array.isArray(row.原因) || row.原因.some(value => typeof value !== 'string') || typeof row.下一步 !== 'string')
          throw new Error('Invalid progress projection')
        const pages = row.关联页面 ? '关联页面本地核验 ' + row.本地回读通过 + '/' + row.关联页面 : '当前范围未登记关联页面'
        const text = [(row.更正已保存 ? '已保存更正' : '更正保存待核验'),
          (row.旧结论已停用 ? '旧结论已停用' : '旧结论停用待核验'), pages,
          ...(row.原因.length ? ['原因 '+row.原因.join('、')] : []), '下一步 '+row.下一步].join('\n')
        if (!available(signal)) throw new Error('Owner changed before presentation')
        return { status: 'ok', text, progress: copy(row), revision: context.revision,
          scope: '当前项目、固定更正事件的本地回执，未核验其他读取入口。', actions: ['重新读取进度'] }
      } catch {
        return unavailable()
      } finally {
        try { closePair.call(capability, { pair }) }
        catch { return unavailable() }
        finally { busy = false }
      }
    }
  })
}

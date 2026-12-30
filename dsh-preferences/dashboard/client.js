// Included in two separate modules of the pinned control plane build.
const hsEventNames = {prompt:'提问', stop:'回合结束', sync:'同步', load:'插件加载'};
const hsResultNames = {ok:'成功', skipped:'跳过', error:'失败'};
const hsErrors = {
  credentials:'请移除凭据或私人资料，再保存偏好。',
  local_required:'请勾选「仅本机使用」。DSH 支持目录和 @ 提及，不支持完整链接。',
  invalid:'请检查场景和内容，使用单行文字，别名之间用 | 分隔。',
  conflict:'条目已变化，或同一场景已有这类偏好。请关闭窗口并刷新后再编辑。',
  csrf:'页面的验证已过期，请刷新页面后再操作。',
  forbidden:'请直接在本机控制台打开个人偏好。',
  busy:'正在处理其他请求，请稍后再试。',
  timeout:'处理超时，请刷新核对结果后再操作。',
  storage:'本机偏好库正忙或暂时不可用，请稍后刷新。',
  unsupported:'请先升级此智能体的本地个人偏好组件。',
  sync_failed:'本机修改已保留，请检查 Hindsight 服务后重试同步。',
  unavailable:'本机状态暂不可用，请检查个人偏好组件和网页服务。',
};
function hsDate(ms) {
  return new Date(ms).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
}
function hsValidSummary(raw) {
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const stamp = n => count(n) && n > 0 && n <= 8640000000000000;
  return raw?.version === 1 && !raw.unavailable && typeof raw.enabled === 'boolean' &&
    [raw.active,raw.localOnly,raw.candidate,raw.pending].every(count) && raw.localOnly <= raw.active &&
    stamp(raw.updatedAt) && Array.isArray(raw.progress) && raw.progress.every(n => count(n) && n <= 3) &&
    Array.isArray(raw.recent) && raw.recent.length <= 20 && raw.recent.every(row =>
      stamp(row?.at) && count(row.ms) && Object.hasOwn(hsEventNames,row.event) &&
      Object.hasOwn(hsResultNames,row.result) && typeof row.label === 'string' && row.label.length <= 80);
}
async function hsLocalRequest(owner, command, token, signal) {
  if (!['127.0.0.1','localhost','[::1]'].includes(location.hostname) || !['codex','dsh'].includes(owner))
    throw new Error('forbidden');
  const headers = {'Content-Type':'application/json','X-Preferences-Client':'dashboard-v3'};
  if (token) headers['X-Preferences-CSRF'] = token;
  const response = await fetch('/api/local-preferences/'+owner, {
    method:'POST', headers, body:JSON.stringify(command), signal, credentials:'omit',
    referrerPolicy:'origin', mode:'same-origin', redirect:'error', cache:'no-store',
  });
  const result = await response.json();
  if (!response.ok || !result?.ok) throw new Error(Object.hasOwn(hsErrors,result?.error) ? result.error : 'unavailable');
  if (result.owner !== owner || !hsValidSummary(result.summary) || !result.csrf ||
      (command.action !== 'summary' && (!Array.isArray(result.items) || !result.items.every(row =>
        row && typeof row.text === 'string' && typeof row.scope === 'string' && typeof row.id === 'string' &&
        ['candidate','active'].includes(row.status) && typeof row.version === 'string')))) throw new Error('unavailable');
  return result;
}
function hsErrorText(err) {
  return Object.hasOwn(hsErrors,err?.message) ? hsErrors[err.message] : hsErrors.unavailable;
}

# 显式中文更正进度入口

已有隔离 DSH 宿主可以使用 correction_progress_command.mjs 的 createCorrectionProgressCommand 显示固定更正事件的三步回执。它是当前宿主的只读命令，没有新增服务、模型工具、网页或权限来源。正式客户端不会因导入模块自动启用。

## 启动绑定

isolated_dsh_factory 的启动 options 可额外提供 progress_binding，三个字段固定为 event_id、query、branch。例如启动方为本次更正选择 event_id 为 trusted-correction、query 为查看本次更正进度、branch 为空串。它与其余 factory 启动绑定一起进入身份摘要，不能由后续用户消息选择任意事件、项目、bank 或本机路径。需要切换事件时由可信启动方建立对应新实例或已有受控启动流程。

工厂对这个精确 query 返回 CorrectionProgressRequest，使用当前同一 ledger、scope 与分支。context/revision 仍经过既有 ProjectWorker、DshReadChannels、DshHostReads 和 VerifiedHostReader 的当前权限及配对校验。普通事实读取继续沿原来源准备路径，未配置 progress_binding 的实例保留原 prepare_context 路径。

DshHostReads 增加独立可选 prepare_query_context(query,*,recheck)，与 prepare_context 互斥。默认 None 不改变旧调用。它在原有当前许可、绑定、问题格式和 busy 检查之后执行，必须返回 awaitable 且结果严格为 None，完成后复核原有当前绑定。工厂仅对启动方固定的进度别名跳过来源 refresh。此分支不调用模型、不重审、不登记新来源，也不刷新页面。

## 宿主命令

宿主在已有当前 owner 的 capability 上构造一次命令。scope、query、call、agent 和 isCurrent 来自当前受控宿主，不能取自模型工具入参。

~~~javascript
import { createCorrectionProgressCommand } from './correction_progress_command.mjs'

const progress = createCorrectionProgressCommand({
  capability: currentOwnerCapability,
  scope: fixedReadScope,
  query: '查看本次更正进度',
  call: currentOwnedReadCall,
  isCurrent: () => existingOwnerIsCurrent(),
})

const result = await progress.read({ signal })
console.log(result.text)
~~~

命令自己创建新的读取 pair，context 和 revision 全部成功且修订一致后才显示状态，最后关闭 pair。它固定原 capability 的方法及实际 call.agent、session 和 header 身份，等待期间替换对象或方法将拒绝。同步权限严格返回 true，异步许可不被采用。错误、取消、配对不符或关闭异常统一显示读取受限，不返回原异常正文，也不保留上次成功数值。重复执行只重新读取，不触发下一步建议中的操作。

## 结果范围

当前结果直接使用已有 correction_progress 的脱敏本地快照，分开显示更正已保存、旧结论已停用和关联页面本地核验数。无关联页显示当前范围未登记关联页面，不能把0/0当作完成。页面本地核验1/1也仅代表当前规范页面回执，不表示全部远程语义页或其他读取入口已同步。外部原件待回查和等待页面回读会明确显示，下一步仅提供建议，允许执行始终为 false。

入口没有配置 correction_semantic_hosts，不调用 protected current 的实时语义页路径，也不调用 Pages.progress、pending 或 reconcile。它不启动维护循环、不通知调度器、不重新提取或补交原件、不执行删除或恢复。页面读取和修复仍由原有独立授权操作完成。被新更正替代、来源被排除、固定事件不存在时，只显示本次进度待核验。

## 隔离验证

~~~powershell
python -B -X utf8 -m unittest tests_guard.test_correction_progress_entry
node --test tests_guard/test_correction_progress_command.mjs
python -B -X utf8 -m tests_guard.pg_dsh_progress_entry --pg-bin $pg --package $package --dsh-sdk-root $sdk
~~~

最后一条通过真实 SDK、私有项目 worker 与临时 PostgreSQL运行中文命令。测试固定关联页仍未回读，实际显示已保存更正、旧结论已停用、本地核验0/1及具体原因。首次进度查询前后，所有本地 SQLite 表的逻辑内容与实际 SQL 文档/fact 均不变，SDK模型调用计数也不变。测试的其他输入生成、提取、向量和 owner 许可为合成依赖，真实模型请求为零。它没有建立正式客户端界面、一般语义准确率、长期体验或独立未见题验收。

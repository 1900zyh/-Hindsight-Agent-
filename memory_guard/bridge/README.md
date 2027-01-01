# coding-agents 0.10.1 隔离读取

适配器只为本地验证生成六个入口副本。它不注册钩子，不替换原安装，也不接管项目中单独存在的 Python Codex 钩子或 DSH 偏好插件。副本引用当前源码树，移动源码后请重新生成。第三方文件留在仓库外。写入、修订、任务、偏好、后台维护和恢复由[可信宿主](../README.md)负责。

## 显式登记 DSH 用户原件

`dsh_owner_intake.mjs` 提供给已有 DSH 宿主的可选事件接入。导入模块不会注册监听器，既有 `stage`、`stageHostCopy`、live/stop 和读取 IPC 行为保持不变。本模块不安装插件，不开启自动上传，不创建网络客户端或偏好调度器。

已在 DSH SDK `0.4.0-rc.2`、Cordis `4.3.0` 的隔离内存会话中验证。宿主在原有 `SessionController.prompt` 接收 owner 请求时持有调用方身份，在创建真实用户消息后登记候选；随后匹配同一 session 对象发出的 `user/message` 事件。SDK 有意省略 owner principal，事件中缺少 principal 不能证明权限。子会话归属、项目、原件版本、隐私限制、父来源与主题均由宿主独立提供。

创建 `bindDshOwnerIntake` 时显式传入 `ctx`、`ownerContext`、`agent`、`ownerPrimarySession=true`、已批准的 `project`、`cwd`、`scopeStamp`、已有的 `identity` 函数，以及 `isAuthorized`、`storeOriginal` 两个宿主函数。文件系统身份一致只证明目录绑定仍匹配，不授予项目权限。

- `ownerContext` 必须是实际 endpoint 上下文，每次 `admit` 重新检查当前 owner invocation。`isAuthorized(admission)` 则同步查询宿主自己维护的当前许可，只有严格返回 `true` 才继续。异步返回值被拒绝，异步阶段无需把已经结束的 invocation 当作授权。
- `admit(request, message, approval)` 只登记完整文本消息。`approval.policy` 显式提供 `record`、`withdrawn`、`subagent`、`temporary`、`project_only`、`quoted`、`chunked` 七个布尔值与 `sensitive` 数组。`approval.provenance` 提供 `version`、`context` 和父原件编号数组 `sources`。`topic` 为 `null` 或宿主审核的 `{ key, value }`。候选与模型输出不能自行授予许可。
- 实际事件必须与登记的 session 对象、消息编号、请求编号及完整消息摘要一致。goal、插件召回、助手和工具消息被过滤。相同文本的两次独立提交仍是两个原件，重复同一消息事件只存一次。
- `storeOriginal(payload, { signal })` 接收不可变的 `source`、可选 `candidate` 和 `admission`。`source` 对应 Python `HostTurn`，JSON 数组须由宿主转为 `sources`、`sensitive` 所需的元组。回执须为 `{ stored: true, turn_id, source_version }` 且与原件相符。这里只确认保存了原件，不能证明任何助手说法已经成为事实。

宿主保存原件时还须通过已有 `PrivacyStore` 或 `GuardedRetain` 限制，并在实际提交时核对实时权限、作用域和取消信号。模块在排队执行前与回执后复查授权和目录，但不能撤销一个忽略信号的回调已经提交的内容。接收原件、学习偏好、判断项目事实是独立步骤。实际偏好学习使用已有 `PreferenceBatch`，继续核对完整原话、版本与预算。

### 保留宿主原有提问流程

以下片段展示接线位置，`host` 代表已经授权并拥有原件索引的宿主。宿主继续负责原有队列、requestId 去重、持久恢复、禁记及撤回流程。它需要在已接收的单条 owner 请求上执行登记，不能仅凭工具参数或历史记录调用。

~~~javascript
import { bindDshOwnerIntake } from './dsh_owner_intake.mjs'
import { identity } from './identity.mjs'

const intake = bindDshOwnerIntake({
  ctx, ownerContext: endpoint.ctx, agent, ownerPrimarySession: true,
  project: host.project, cwd: host.cwd, scopeStamp: host.scopeStamp, identity,
  isAuthorized: admission => host.isCurrentGrant(admission),
  storeOriginal: (payload, options) => host.storeOriginal(payload, options),
})

try {
  // Place this command branch in the existing host, without replacing its
  // queue or request-id policy. Message creation belongs to that host.
  async function acceptOwnerInput(request, source) {
    const message = createUserMessage({ content: request.content, source })
    let tracked = false
    const approval = host.reviewOriginal(request, message)
    if (approval.policy.record && !approval.policy.withdrawn && !approval.policy.subagent) {
      try {
        intake.admit(request, message, approval)
        tracked = true
      } catch { host.reportMemoryFailure('admission_rejected') }
    } else {
      await host.applyExcludedOriginal(request, message, approval)
      intake.skip(request, message)
    }
    try { agent.followup(message) }
    catch (error) {
      if (tracked) {
        try { intake.cancel(message.id) } catch {}
      }
      throw error
    }
    return { accepted: true }
  }
  await host.runSession()
  await agent.whenIdle()
  await intake.flush()
} finally {
  // Also detach the host endpoint when its session lifetime ends.
  intake.dispose()
}
~~~

原件登记失败只报告记忆处理失败，普通提问沿用宿主原有规则。禁记输入先由宿主完成既有的禁记限制和派生追踪，再调用 `skip(request, message)` 登记即将出现的用户事件。此方法核对当前 owner、会话、请求及完整消息的一致性，只保留身份摘要，不持有正文、候选或存储回调。对应事件被过滤，后续获准输入仍可正常登记。它不会写入禁记限制，不能用它替代 `PrivacyStore.guard` 或宿主撤回流程。

只省略 `admit` 会让实际事件缺少独立登记，`flush()` 将拒绝本次处理。`skip` 还占用本绑定的消息和请求编号，不能将同一输入再次登记为可学习原件。它不授予存储权限，因此不会调用 `isAuthorized` 或 `storeOriginal`；owner 与目录核对仍必须通过。SDK 的事件观察器不会等待异步存储，`whenIdle()` 也不代表原件已保存；开始后续学习前必须 `await intake.flush()`。保存异常、回执不符、原件事件未到或取消的排队任务会使 `flush()` 拒绝，不得向用户报保存成功。

`cancel(messageId)` 支持尚未收到事件、排队和正在保存的登记，对在途回调发送独立取消信号。已确认保存的原件须走宿主撤回流程。`dispose()` 移除监听并立即删除排队正文，向在途回调发送取消。宿主 Promise 尚未结束时 `pending` 仍大于零，模块不会为了表示取消而假报回调已经停止。回调不结束可能使 `flush()` 持续等待，宿主应使用自身的限时和退出管理。

模块在交给存储回调后释放自身正文引用，`retainedPayloads` 仅统计尚未交付的正文。消息身份和摘要保留到本次绑定销毁，用于事件去重。宿主索引、SDK 会话及存储回调自行持有的内容不在此计数内。固定错误码不包含原始异常，完整异常诊断由可信宿主另行管理。新实例不恢复旧许可或消息索引，原件存储必须自己提供单调变更序号、幂等和崩溃恢复。

### 核对实际 SDK 连接

`node --test tests_guard/test_dsh_owner_intake.mjs` 检查身份、授权变化、事件去重、内容释放、取消及错误回执。指定 `--dsh-sdk-root` 的完整隔离报告还运行 `dsh_owner_intake` 组。也可从仓库根目录单独执行，最后一个路径须为新的输出文件。

~~~powershell
node tests_guard/dsh_owner_intake_sdk.mjs $repo $sdk $package $python $output
~~~

此检查使用真实 `SessionController.prompt`、内存 session 事件、`PreferenceBatch`、`PrivacyStore` 和官方 staged DSH 入口，固定脚本响应及偏好判断。三次 owner 输入保存各一次，重复事件不重复保存，goal 与插件召回不登记；自动偏好在学习后出现、原件撤回后消失，手动偏好始终保留。测试只用临时 JSON 索引和 SQLite，完成后清理。它没有验证正式网络授权网关、生产 SessionCommands 的完整队列、持久恢复、正式安装或真实模型答案。

指定 SDK 的报告还执行 `pg_dsh_owner_retain`，把真实 SDK 用户事件交给父进程固定的 `GuardedRetain` 与临时 Hindsight 1.4.1 引擎。父子通道仅有测试宿主持有的标准输入输出，库、客户端和引擎请求上下文由父宿主固定。两份获准原件经实际引擎提交后用独立只读 SQL 核对，重复原件返回 `duplicate`，版本冲突返回 `conflict`，不会覆盖原文。禁记轮先持久登记限制再 `skip`，禁记原件、同轮重放及派生原件都不触发提取，后继普通轮仍能保存。此测试不执行删除，也不把保存原件或脚本提取结果直接登记为已核验项目事实。

该组合使用新建临时 PostgreSQL 集群和元数据级追踪，语言与向量响应固定为脚本。`GuardedRetain` 的 `retained` 或精确 `duplicate` 才能映射为登记器的保存成功回执，`conflict`、`review`、`blocked` 和 `excluded` 均不能伪报成功。完整生产队列、崩溃恢复、正式接线及真实模型能力仍需分别核验。

### 用持久交接队列连接保存回调

Python 宿主可显式使用 [`OriginalOutbox`](../original_outbox.py) 保存脱敏后的加密副本。以下函数可放入已有宿主，参数中的 `outbox`、`writer` 与 `recheck` 都由该宿主独立绑定。`recheck` 是同步无参函数，应持续查询本次 `admission` 对应的当前许可、项目身份、原件版本和取消状态。跨进程调用方式及取消状态传递仍由宿主提供，本模块没有生产写入 RPC。

~~~python
from memory_guard.turns import HostTurn


async def store_original(payload, *, outbox, writer, recheck):
    source = dict(payload["source"])
    source["sources"] = tuple(source.get("sources", ()))
    source["sensitive"] = tuple(source.get("sensitive", ()))
    turn = HostTurn(**source)
    queued = outbox.enqueue(turn, recheck=recheck)
    if queued.get("status") not in {"pending", "duplicate"}:
        raise RuntimeError("Original handoff rejected")
    receipt = await outbox.deliver(turn.turn_id, writer, recheck=recheck)
    if (receipt.get("status") not in {"retained", "duplicate"}
            or receipt.get("turn_id") != turn.turn_id
            or receipt.get("source_version") != turn.version):
        raise RuntimeError("Original storage unconfirmed")
    return {"stored": True, "turn_id": turn.turn_id,
            "source_version": turn.version}
~~~

该函数只处理 `payload.source`。`candidate` 仍由既有偏好流程独立核验。JavaScript 宿主的 `storeOriginal(payload, { signal })` 应把本次信号持续传入其 Python 宿主维护的状态，不能仅在启动时复制一次许可。只有函数取得实际 `retained` 或精确 `duplicate` 时，才把回执映射为登记器接受的 `stored=true`。本地 `pending`、`busy`、`review`、冲突、取消和拒绝均不能伪报保存成功。

保存过程中进程退出或丢失回执后，新宿主须重新核实当前授权，可用 `pending(recheck=...)` 发现按序排列的待交付或待核对轮次，再逐项重新授权并调用 `deliver`。清单只含序号、轮次、版本和状态，已保存及已排除项不列入。队列先做只读回查，缺失时仍保留 `review`。只有确认先前远端请求已结束的可信宿主才能显式选择 `retry_absent=True`。该选择保留原轮次及文档身份，不赋予新授权，也不能代替远端请求状态核查。

上述只读回查仅指远端引擎查询，本地预检和队列状态仍可能写入隐私、来源关系与核对结果。副本使用 Windows DPAPI，无明文降级，独立隐私库应保留在队列备份与恢复之外。队列 API 和宿主调用示例不会自动接入正式安装，也没有提供全客户端单调变更流、长期完整原文存储或跨进程原子提交。M099、彻底擦除和新增副本的逐层清理验收不在本轮范围。

### 接入实际 DSH 命令控制器

[`dsh_controller_stage.mjs`](dsh_controller_stage.mjs) 可以为已复核的本机 DSH `0.4.0-rc.2` 公共控制器 bundle 生成新的外部副本。它同时校验包名、版本、MIT 许可和 `lib/index.js` 的 SHA256，仅接受已审查的具体构建。输出旁保留原许可，第三方源码不进入本仓库。生成文件继续引用该安装中的依赖和当前仓库的适配器，移动或升级后须重新核对并生成。它没有修改正式 SDK 或注册到桌面应用。

连接发生在实际 `SessionController.prompt` 与其构造器创建的 `SessionCommandController` 内。原有附件准入、消息创建、队列、steer 与 requestId 去重仍由该控制器处理。适配器不替换 `commands.prompt`，也不改写 agent 的方法。未配置持久准备时，普通准入保持同步。禁记处理或持久准备需要等待时，重查原有去重后再派发。同一绑定的并发相同请求共用一次准入。

以下流程用于宿主启动时选择受控控制器副本，执行前该上下文尚未注册其他 `SessionController`。`host` 表示独立持有授权、隐私和保存能力的可信宿主，不能由模型或用户消息构造。

~~~javascript
import { pathToFileURL } from 'node:url'
import { stageDshController } from './dsh_controller_stage.mjs'
import { bindDshControllerIntake } from './dsh_controller.mjs'

const staged = stageDshController(host.reviewedControllerPackage, host.newControllerFile)
const { SessionController } = await import(pathToFileURL(staged.output).href)
const controllerPlugin = ctx.plugin(SessionController, host.controllerOptions)
await controllerPlugin.await()
const binding = bindDshControllerIntake({
  controller: ctx.sessionController, ctx, agent, ownerPrimarySession: true,
  project: host.project, cwd: host.cwd, scopeStamp: host.scopeStamp, identity,
  reviewOriginal: (request, message) => host.reviewOriginal(request, message),
  applyExcludedOriginal: (request, message, approval) =>
    host.applyExcludedOriginal(request, message, approval),
  isAuthorized: admission => host.isCurrentGrant(admission),
  storeOriginal: (payload, options) => host.storeOriginal(payload, options),
  onMemoryFailure: code => host.reportMemoryFailure(code),
})
try {
  await host.runSession()
  await agent.whenIdle()
  await binding.flush()
} finally {
  binding.dispose()
  await controllerPlugin.dispose()
}
~~~

`reviewOriginal` 为同步宿主回调，返回前文的 `policy`、`provenance` 和 `topic`。宿主在这里绑定实际请求和实际消息，独立登记后续 `isAuthorized` 需要的许可。禁记回调可以异步，但须先持久保存限制再返回。`storeOriginal` 可使用前文的 Python 队列交接，跨语言的实际传输、实时授权和取消仍由宿主负责。未配置生产写入 RPC 或自动启动的 Python 服务。

运行期用异步上下文配对同一次真实调用、命令对象、请求、消息和当前 owner 身份。Cordis 的逐调用代理保留实际调用上下文，查找绑定时核对其原始服务身份。显式带非 owner principal 的消息不进入本原件采集，之后的 owner 输入仍能处理。没有独立准入的 owner 形态事件继续拒绝，不能用缺少 principal 推断权限。每份绑定服务一个明确的主会话，不自动接纳其他会话或子智能体。同一个受控 controller 可以按不同 session 显式创建多份绑定，各自维护准入、去重、取消与许可。

准入、保存或回执错误只报告固定记忆错误码，普通输入继续遵循控制器接收规则。成功接收输入不表示保存完成。`flush()` 的成功回执才确认本绑定实际消费的原件处理结束，读取扩展计数请用 `status()`。卸载移除绑定与监听，后续命令继续执行原有流程。取消会通知尚未结束的保存，已经提交的内容仍需独立核对，不能声称回滚。

未配置下述持久准备回调时，输入接收至消费期间仍有持久化缺口。原件入队发生在匹配 `user/message` 事件之后，仅进入 SDK inbox 的消息可能尚无加密队列记录。本连接不会把仅被接收的排队项提升为已保存原件。

`pg_dsh_controller` 使用实际公共控制器及其真实 commands、临时 JSONL 会话后端、`OriginalOutbox` 和临时 Hindsight 引擎，检查普通 queue、并发重复 requestId、steer 模式、显式非 owner、禁记、卸载及提交后未知回执核对。该 steer 检查从空闲智能体提交，不证明运行中抢占行为。语言流与向量响应均为脚本，附件与 UI 依赖为必要的受控夹具，不证明真实附件系统、桌面加载、远端权限或最终模型回答。官方读取插件须继续使用受控 `stage` 或 `stageHostCopy` 副本，其上游自动写入保持关闭，避免另一条未经本准入核验的上传路径。

### 持久准备与跨进程恢复

可信宿主可显式创建 [`PreparedOriginals`](../prepared_originals.py)，并在 `bindDshControllerIntake` 中提供可等待的 `prepareOriginal(request, message, approval)`。回调在实际消息创建后、原控制器派发前保存准备身份。准备与引擎交付使用独立索引，准备成功不表示 SDK 已接收或消费输入。未传回调时保持原有行为。

Python 宿主调用 `PreparedOriginals(ledger, bank_id=bank_id)`，再调用 `prepare(turn, admission, message_digest=message_digest, recheck=...)`。`turn` 为宿主从实际请求核定的 `HostTurn`，`admission` 含 `session_id`、`message_id`、`request_id`、`owner`、`primary_session` 和 `scope_identity`。轮次编号必须与会话及消息组合一致。实际消息摘要由 [`preparedMessageDigest(message)`](dsh_recovery.mjs) 对完整 id、role、content 和 source 规范化后计算，不能从抽取摘要或模型输出重建。

索引使用 Windows 当前账户 DPAPI 保护脱敏原件、身份、原始全文摘要和消息摘要，保护失败无明文降级。它绑定当前客户端、项目、库与独立隐私库身份，不保存可在重启后恢复的授权。`prepare` 返回 `prepared` 或一致 `duplicate` 后，JavaScript 宿主才返回匹配的准备回执。

~~~javascript
return { prepared: true, session_id: request.sessionId, message_id: message.id,
  request_id: request.requestId, source_version: approval.provenance.version }
~~~

准备回调返回后重新核对原请求、消息摘要、批准内容、owner 上下文、当前目录、许可与取消状态。真实 dispatch 及上传回执提交成功后，受控控制器等待 `ctx.sessions.flush(session)`，严格要求返回 `true`。宿主还须确认该服务绑定实际持久后端，仅有同名回调不能证明物理保存。普通 `{accepted:true}` 仍表示原控制器已接收，新增 `binding.acceptance(requestId).state` 单独返回 `prepared`、`durable`、`review` 或 `unknown` 等记忆状态。准备失败或持久屏障失败不能声称输入已回滚，也不能报告持久保证。

已消费原件在调用 `storeOriginal` 前还会等待该会话持久屏障，并复查授权与取消。屏障失败时不会调用保存回调。当前 `status()` 附带 `prepared`、`durableAccepted`、`acceptanceReview` 和 `consumptionDurable` 计数，属于本绑定诊断，不作为跨重启接受凭据。对已准备、接受持久状态未确认的同号重试，可在原控制器去重后补核持久屏障，不重新派发输入。

重启后在 fresh grant 下调用 `prepared.pending(recheck=...)`，取得受保护准备清单。宿主通过 SDK 公共 `sessionPersistence.open(id, 'read')`、handle 的 header 与 inheritedEventCount 以及 `handle.read().events` 构建完整日志，再调用 `foldPreparedMessage(log, descriptor)`。descriptor 使用清单中的会话、消息、请求、版本和摘要，日志必须来自独立核验的正确存储。折叠器只读，不授予恢复权限。

| 折叠状态 | 原件交接规则 |
| --- | --- |
| `queued` | 输入仍在 next-turn 或 next-step，继续由 SDK 管理，不交付记忆引擎。 |
| `consumed` | 完整消息摘要匹配且有自有会话消费事件，可交当前宿主进一步核验。 |
| `changed` | 同编号正文或 source 已变，旧准备不能用于保存新文或旧文。 |
| `removed` | 已移除且没有重新插入或消费，不交付。steer 的移除再插入按完整顺序处理。 |
| `review` | 缺少接受、继承原件、日志不完整或互相矛盾，均不交付。 |

只有宿主独立核验持久存储、当前来源和完整消费证据后，才能构建 `PreparedObservation(client, project, bank_id, admission, source_version, message_digest, state, text, durable)` 并调用 `prepared.confirm(turn_id, observation, recheck=...)`。严格 `durable=True`、`state='consumed'`、作用域、版本、准入身份、完整消息摘要和原全文摘要都必须匹配，才返回已保存的脱敏 `HostTurn`，其余返回 `None`。这个类型是可信宿主契约，不应作为模型或外部请求可直接调用的授权入口。

宿主将确认后的轮次交给既有 `OriginalOutbox.enqueue` 和 `deliver`。准备记录在 confirm 后仍可发现，以便交接中断后重试，outbox 继续按同一轮次核对重复与未知提交。新增准备索引没有自动恢复授权、后台扫描、网络服务、保留期或清理调度。它与会话日志、隐私库和引擎不共享原子事务。隐私限制应独立保留，不能随旧索引回滚。

`pg_dsh_prepared` 使用三次实际 SDK 进程与同一临时 JSONL 存储，前两次直接退出并跳过清理，再由新进程公共只读接口分别核对排队与消费状态。真实控制器处理编辑与移除，旧准备均不能放行。仅完全匹配的已消费输入在 fresh grant 下补入加密 outbox 并写入临时真实引擎，重复不再提取。正文编辑的新批准版本自动接线、生产加载、真实模型回答和 M099 擦除验收仍需分别完成。

## 在隔离宿主中回查原件

默认本地网关每次查询启动一个短时 Python 进程。`checked_context` 先读取上下文，再重新打开账本核对修订，任一步失败都不输出候选。网关接收两份回执后另核对修订和项目映射。一次调用共用 4 秒时限，不跨请求保留进程或缓存。绑定宿主的副本仍分两次请求，以便复查外部原件。

`VerifiedHostReader` 默认逐一核对宿主选定的原件。需要按问题检索时，可信宿主可传入同步函数 `allow_mixed_recall(query)`，逐次核对本轮记录限制、项目范围和向量服务的出站许可。仅在它明确返回 `True` 时，才会将非空的当前问题交给引擎的事实、经验和观察混合检索。固定背景和由日历读取器处理的历史问题沿用原路径。引擎预算为 2,000 令牌，检索及初次原件核验限时 2.5 秒，为返回超时提示和复查留出时间。检索结果须能关联到允许的原件，交付前再核对修订和已选来源。

默认 `stage` 生成的副本只能查本地账本。对必须回查 Hindsight 原件的来源，单独启动时只会得到待核验。用 `stageHostCopy(source, output)` 显式生成另一份绑定宿主的副本。两种方式均按固定摘要检查插件源码，均不注册到已安装的客户端。

1. 父进程为每个通道固定项目目录、客户端、库、分支、时区和已审核的来源清单。核对进程身份及真实授权，创建 `VerifiedHostReader(ledger, sources, specs, branch=..., time_zone=...)`。原件失效时它会登记禁用限制。对历史日期沿用本地时间查询，不能用今天的原件代替过去的依据。
2. Codex 子进程使用宿主创建的专用 Node IPC 通道。请求包含 `id, scope, operation, query`，父进程核对预先绑定的范围，返回同一编号的 `{id, data}` 或 `{id, failed: true}`。DSH 在独立宿主进程导入 `host.mjs`，调用一次 `bind(callback)`。回调接收范围、操作和查询。宿主应核对全部范围，不接受工具传来的路径或连接参数。
3. 每次读取在同一通道依次调用 `request(client, project, 'context', query, branch)` 和 `request(client, project, 'revision', '', branch)`。后一次重核实际注入的原件和修订。首份结果仅供网关暂存。通道同一时间只服务一组请求，超时、断线或格式异常后须重建。已明确拒绝的过时读取可在下一问重新查询。

`tests_guard.pg_cycle` 在两个临时项目上测试钩子及 recall、read_page、reflect 工具。Codex 的两个钩子会话共用当时的 MCP 进程，切换恢复目录时重开进程。DSH 由测试端驱动原生插件事件。测试恢复的是本地账本，PostgreSQL 删档和恢复由另外的测试负责。这里只验证程序返回的内容，未运行交互式桌面客户端或生成模型。

## 离线验证

在仓库根目录运行，需要 Git、Node.js 和 Python。未指定本机包路径时，仅验证路由、身份和本地 Python 网关，依赖入口副本的测试会跳过。指定包路径后，还会在临时目录运行六个入口的副本。测试只使用合成配置、临时 Git 仓库和临时数据，结束后自动清理。TAP 输出中的 `# guard-receipt` 行附带 Base64 编码的 UTF-8 JSON，记录实际读取值、修订事件和来源编号。`tests_guard.report` 会自动解码并收录在 `results.node.diagnostics`。

这些测试检查 Codex 钩子的标准输出、MCP 标准输入输出、DSH 插件的待发消息和原生工具返回值。DSH 的事件由测试驱动。测试不启动桌面会话、不调用模型，不能据此推断用户会看到怎样的最终答复。

- 两端分别把版本从 6 更正为 7，检查原会话、新会话、压缩后的背景、长归档后的短追问及工具读数。对同名项目，DSH 在同一代理上切换目录，MCP 为两个目录分别维持一个进程。
- 先恢复指定任务，再切换主题，最后输入“继续”。验证候选任务、等待选择的提示和禁止执行标记，并对比两份任务库的读取前后内容。
- 先确认原始记录可读，再禁记来源或撤销依据。检查原会话、历史注入、固定背景及工具读取，确保无关事实仍然可用。对子会话另测主会话可读的偏好和项目记录。
- 暂时移走 Codex 测试库，检查 DSH 仍能独立恢复任务。在两端的临时任务库上持有排他锁，触发实际网关超时，确认先前页面的部署日期没有进入故障提示。

~~~powershell
node --test --test-reporter=tap tests_guard/test_bridge.mjs
$env:MEMORY_GUARD_TEST_PACKAGE = 'C:\packages\coding-agents'
node --test --test-reporter=tap tests_guard/test_bridge.mjs
~~~

## 检查点不可用时

M038 检查任务库暂时不可用但项目账本和来源限制仍可核对的情况。测试先在两端写入合成检查点，再暂时移开各自的测试任务库。重新提问时，Codex 钩子、DSH 待发消息、MCP 和 DSH 原生工具都要提示只读降级，检查点列表为空，`允许执行` 为 `false`。`hindsight_reflect` 的 `verified_answer` 此时是降级提示。测试随后恢复文件，检查任务可重新读取且不会自动执行。

提示中的 UTC 时间来自最近一次已核验的**检查点写入**。它不能证明原进程仍在运行，也不能确认后续进度。仅当任务库与项目账本在写入时都使用 SQLite 的 `DELETE` 回滚日志模式，才会在同一事务中保存这份时间记录。时间记录只含去标识的任务、分支和来源信息、时间及校验摘要。它不保存任务正文或授权。若缺少记录、来源已禁用、匹配多项任务或账本身份无法确认，不显示具体时间。任务服务恢复后仍须先核对原运行状态、回执和当前权限。

在仓库根目录设置好前述 `MEMORY_GUARD_TEST_PACKAGE` 后，可仅复测这一项。确认 Node 输出中该项实际执行，未标为跳过。组合报告的 `results.node.diagnostics` 中，查看 `scenario` 为 `M038` 的 `times`、`filesUnchanged`、`checkpointBodiesExposed` 和 `recovered`。整个项目库缺失或网关超时的行为另见下文。

~~~powershell
python -B -X utf8 -m unittest tests_guard.test_degraded
node --test --test-reporter=tap --test-name-pattern=M038 tests_guard/test_bridge.mjs
~~~

## 在新目录单独运行

以下示例在独立 PowerShell 7 窗口运行。先将包路径替换为已安装的 0.10.1 根目录，目标目录须在源码树和原包目录外且尚未创建。脚本核对版本和六个入口的文件摘要。示例使用临时目录、独立配置与合成记录。

~~~powershell
$package = 'C:\packages\coding-agents'
$base = Join-Path ([IO.Path]::GetTempPath()) ('memory-guard-' + [guid]::NewGuid().ToString('N'))
$project = Join-Path $base 'demo'
$copy = Join-Path $base 'copy'
New-Item -ItemType Directory -Path $project -Force | Out-Null
node memory_guard/bridge/stage.mjs $package $copy
if ($LASTEXITCODE -ne 0) { throw '无法生成隔离入口' }
$env:MEMORY_GUARD_HOME = $base
$env:MEMORY_GUARD_PYTHON = (Get-Command python -CommandType Application | Select-Object -First 1).Source
$env:HINDSIGHT_CONFIG = Join-Path $base 'isolated.json'
$env:MEMORY_GUARD_ENABLED = '1'
$identity = node memory_guard/bridge/identity.mjs codex demo $project
if ($LASTEXITCODE -ne 0) { throw '未确认目录身份' }
@{
  mapPathToBank = @{ $project = 'demo' }
  sessionContext = @('page:memory-guard-current')
  harnesses = @{ codex = @{ memoryGuardIdentities = @{ demo = $identity } } }
} | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $env:HINDSIGHT_CONFIG -Encoding utf8
'{"client":"codex","project":"demo","claim":{"subject":"demo","attribute":"build"},"event_id":"e1","source":"doc1","kind":"world","value":"6"}' | python -m memory_guard ingest
@{cwd=$project; prompt='demo'; session_id='qa'} | ConvertTo-Json | node (Join-Path $copy 'dist/codex-hook.js')
~~~

仅在新启动的隔离进程设置开关。MEMORY_GUARD_ENABLED 设为 1 才会读取网关。未设置、设为 0 或其他值时，隔离入口不交付记忆，也不会回到上游服务。MEMORY_GUARD_PYTHON 可省略，默认调用 python。配置文件必须是 MEMORY_GUARD_HOME 内的绝对路径。

禁用、子会话、身份未确认或读取途中切换项目时，钩子不注入内容，工具拒绝读取。对于已核实且允许读取的项目，单次网关调用限时 4 秒。项目库不可用、网关超时或修订在交付前变化时，钩子仅提示本端查询失败或超时，工具返回错误。提示要求向用户说明限制、重新核验现状，并禁止根据旧记录或其他客户端的数据执行任务。

| 入口 | 启用后的行为 |
| --- | --- |
| codex-hook.js | UserPromptSubmit 使用当前工作目录和本轮问题。autoInject 为 none 时跳过自动召回。 |
| codex-sessionstart-hook.js | 配置了非空 sessionContext 时提供已核验背景。忽略原始页面与 mental model 正文。 |
| codex-live-hook.js、codex-stop-hook.js | 不消费待发提示，不上传记录，不做后台同步。 |
| dsh.js | 按当前执行者的工作目录读取。首次提问与后续提问均按本轮主题召回，清理待发消息中的旧 plugin:hindsight 注入。若 autoInject 为 none 且显式配置非空 sessionContext，只在首次步骤提供已核验背景。原生工具每次调用都确认目录。 |
| mcp-server.js | 由 HINDSIGHT_MCP_HARNESS 指定 codex 或 dsh。项目目录来自 HINDSIGHT_MCP_PROJECT_CWD 或进程工作目录。仅开放 list_pages、search_pages、read_page、recall 和 reflect 五个 hindsight_ 只读工具。 |

## 返回内容与宿主职责

这些入口只读取本地证据。单库试用的阶段控制、删除计划和备份恢复均由[可信宿主](../README.md#单库试用与停止条件)单独管理。启用副本读取不会开启上述功能。

- 页面工具使用单一虚拟页 `memory-guard-current`。`hindsight_reflect` 的 `answer` 保留证据上下文，`revision` 是快照标识。程序可以直接判定时，另有 `verified_answer` 字段，可能包含“待核验”、降级或等待选择的提示。缺少该字段时只取得上下文。钩子仍只向宿主注入上下文，宿主负责形成最终回答并在发出前复核，任何工具结果都不授予操作权限。
- 副本通过 `python -m memory_guard bridge` 读取本地账本，普通问题调用 `respond`，不访问在线服务、历史页面摘要或生成模型。来源标识以 `hs-` 开头的外部依据需要宿主通过 `read_verified` 或 `RecallGate` 实时回查。外部决定的历史查询由宿主调用 `verified_history.recall_decision`，并明确指定查询时刻。
- 本地决定的历史问答需要宿主在项目库、客户端或全局配置中设置 `memoryGuardTimeZone`，支持 `UTC` 或固定偏移，如 `UTC+08:00`。该选项不自动推算夏令时，省略年份时按指定时区的查询当年解释。桥接支持指定一个明确日期和唯一对象的本地 `decision` 记录，例如“离线同步在 2026 年 6 月 2 日和现在分别用什么方案？”或“通知通道在 2026 年 3 月 3 日实际用什么方案？系统当时能确认吗？”缺时区、对象不明、同一天内有变化却未给时刻时，应先核对相关信息。更复杂的时间或范围比较由宿主处理。
- 每次交付前复查项目指纹、分支和网关快照标识。DSH 只采用最后一条用户或目标消息作为提问。检索跳过已标记的历史区块，超长输入优先保留末尾的新问题。已进入宿主历史的文字无法由适配器撤回。能识别的子会话不读取记忆。若 MCP 宿主没有子会话标识，需为子会话单独启动进程并设置 `MEMORY_GUARD_SUBAGENT=1`，或不给子会话绑定该工具。
- 停用时在启动入口副本前设置 `$env:MEMORY_GUARD_ENABLED = '0'`，已运行的 MCP 或插件进程需由宿主结束后再以新环境启动。该开关只控制副本的读取，不能停止独立的宿主写入与后台任务。上面的手工示例结束后，关闭示例窗口，按需保留或清理本次生成的 `$base` 目录。

## 可运行的 DSH 隔离宿主

`memory_guard.dsh_host.DshHostRuntime` 现在负责真实 Python 父进程与 SDK 子进程的启动和关闭。子进程执行 `dsh_runtime.mjs`，由启动时指定的可信 JavaScript `createHost(options)` 提供实际 SDK 服务、分阶段生成的控制器、唯一主会话及当前授权。它创建 `createDshLifecycle`，启动时自动发现准备原件，并通过 `ctx.sessionPersistence.open(session_id, 'read')` 独立读取完整持久日志。

恢复按准备描述符核对会话、消息、请求、版本和正文摘要。只有日志证实已经消费且当前重新授权的原件，才经 `DshHostStorage` 确认、加密入队及 `GuardedRetain` 交付。仍在排队、已编辑、已移除或无法核实的项目保持原状态。单项待复核结果保留，不妨碍宿主检查其他项目。未知引擎结果沿用只读核对，不自动开启 `retry_absent`。

### 启动装配

Python 启动工厂应使用已独立核实的 `Ledger`、`HindsightSources`、项目与库对应关系创建 `DshHostStorage`，传入 `scope_identity` 和同步 `is_authorized(admission)`。后者每次查询当前的主用户记录许可，保存的旧 admission 不会恢复许可。`DshHostRuntime` 另需同步无参 `is_authorized`，用于确认父进程绑定、取消及关闭状态。两种检查均须严格返回 `True`。

运行时构造参数还包括 Node 可执行文件和 JavaScript bootstrap 的绝对路径、独立工作目录、显式环境字典、启动选项及可配置的等待时限。默认等待时限为 30 秒。环境不会自动继承正式客户端配置或提供模型凭据。启动选项作 JSON 副本，进程中的输入命令不能更换 bootstrap、存储对象或授权函数。

JavaScript `createHost(options)` 返回以下已绑定对象与函数。

| 成员 | 职责 |
| --- | --- |
| `ctx`、`controller`、`agent` | 实际 SDK 上下文、经核验的 staged public controller 和唯一主会话 |
| `ownerPrimarySession`、`project`、`cwd`、`scopeStamp`、`identity` | 独立确认主会话及稳定项目目录身份 |
| `isAuthorized(admission)` | 同步查询本次允许记录的原件身份，恢复时重新决定 |
| `reviewOriginal(request, message)` | 由可信宿主审查来源、版本、敏感字面量和禁记策略 |
| `ownerContext` | 实际 owner 调用上下文，显式 prompt、updateQueue 和 resumeQueue 使用它 |
| `close()` | 关闭本实例拥有的 SDK 服务及句柄，释放等待中的工作 |
| 可选 `command(payload, {signal})` | 由启动工厂选择的宿主扩展命令，入口消息不能指定脚本或函数 |

已有可信 Python 工厂可以直接调用 `await runtime.start()`，就绪结果包含恢复逐项结果和生命周期状态。也可令独立 Python 文件导出 `create_host()` 返回该运行时，再通过命令行启动。可选 `close_host()` 在退出时关闭工厂拥有的引擎。

~~~powershell
python -B -X utf8 -m memory_guard.dsh_host --bootstrap C:/isolated-host/startup.py
~~~

命令行从标准输入接收逐行 JSON，含 `id`、`operation` 和 `payload`。支持 `prompt`、`updateQueue`、`resumeQueue`、`recover`、`flush`、`status`、`host` 及 `shutdown`。它是可信本机启动接口，没有网络监听器。不要把它直接暴露给模型或未经授权的进程。启动文件和 SDK 服务装配由宿主提供，仓库没有自动发现或复制正式 DSH 配置的安装器。

### 取消、关闭与证据范围

私有父子通道核对每次启动的随机标识、操作及递增编号。父进程持续读取协议并监测 SDK 退出，与实际存储并发执行。丢失通道、进程退出或关闭会先使本实例许可失效，再取消未完成存储。显式恢复命令的取消信号传入日志核验与交付。等待超时不会重发原请求，发送失步后该实例关闭。

关闭先撤销生命周期，再并行关闭 SDK 与等待存储收尾。进程创建尚未返回时收到关闭或启动取消，仍会等待取得进程句柄并回收，不会继续发送初始化。多个关闭调用共享实际收尾任务，取消某个等待者不会取消收尾。超过配置时限仍未退出的 SDK 子进程会被终止。已经尝试的远端写入可能已提交，关闭和取消均不报告回滚成功，下次启动仍需新许可及独立核对。`flush` 的取消只检查本次等待，不取消其他调用者的工作。现有准备回调没有逐条 prompt signal 参数，取消时可能留下本地加密准备记录，控制器会在返回后拒绝继续派发。

`tests_guard.pg_dsh_lifecycle` 通过启动实际运行时验证完整流程。五个独立 Python 宿主和八个 SDK 进程使用共享的临时 JSONL 日志与临时真实 Hindsight 引擎。无授权启动不交付，重新授权后只保存已消费原件，再次重启不重复提取。队列编辑和移除使用真实公开控制器，父测试不手工调用确认、入队或交付。语言、向量回复及本次测试许可均为合成实现。

同一套件另有独立的实时输入用例，使用另一份临时项目和库。空闲主会话收到 `mode=queue` 的新请求后，由 SDK 的 `followup` 自动开始消费。运行中的生命周期在消费持久屏障后独立读取日志并保存原件，不经过启动恢复命令。用例以两个文本块输入，并核对保存正文保留两块内容及块间换行。同一请求再次提交时，只有一条用户消息、一份原件和一次脚本化事实提取。这个用例与前述五阶段恢复证据分别记录。

此验证覆盖隔离宿主的自动恢复。正式 DSH 桌面加载、Codex 原件生命周期、编辑后新版本自动重新批准、任意断电、真实模型效果及单库正式试用仍待完成。它不会修改现有正式安装，也没有新增内置生成模型。

## 同一隔离宿主的读取与用户更正

`DshHostReads` 将固定的项目账本、HindsightSources、网关 home、分支、时区及独立读取许可绑定到运行时。Python 创建 `DshHostRuntime` 时可传 `memory_reads=reads`，读取和原件保存必须使用同一账本、库及引擎。`reader_factory()` 由可信启动工厂固定，每次 context 创建实际 `VerifiedHostReader`，对应 revision 使用同一个实例。失权、取消、通道结束或账本文件替换均拒绝交付。这个读取许可与允许记录原件的许可分别检查。

JavaScript 启动工厂的第二个参数提供 `{bindMemoryReader}`。在加载 `stageHostCopy` 的官方插件副本之前调用它，即可将原有 context 与 revision 请求接到父进程，输入命令不能选择另一个读取器、账本或授权函数。`host.mjs` 的绑定回调现在接收第四参数 `{signal}`，4 秒超时及关闭均取消未完成调用，迟到回执不会恢复已关闭通道。

`createDshSdkHost` 提供非测试的 SDK 服务装配入口。它在显式传入的本地 SDK、coding-agents、staging 和 sessions 目录中创建本实例的上下文，核对当前适配版本，复用控制器摘要和许可证副本，通过 `provideServices(ctx)` 接收实际语言、附件、上传和其他宿主服务。`openPrimary(ctx)` 与 `ownerContextFor(ctx, agent)` 分别由宿主核实主会话与当前 owner。它不会自己创造登录身份、模型或记录许可，不会导入正式配置，关闭仅作用于本实例拥有的服务。SDK 服务正文摘要记录在返回清单中。

Python 存储可显式配置同步 `review_correction(turn, admission)`，参数来自完整公开日志核验后的脱敏 `HostTurn`。普通属性的明确用户更正可返回 `UserRevision(claim, value, action, expected)`，支持 fact、change、correct。宿主应先确认对象、范围和含义，不能把模型生成 JSON 直接当作授权。未解决含义时回调抛错，返回 None 仅代表已经审核、本轮没有本地修订。

本地 qualify 操作复用原件消费确认、当前许可与隐私核验，使用固定的轮次及版本派生事件号，kind 始终为 user。重复相同更正保持幂等，不同提案不能复用同一事件覆盖。普通用户更正无需等待远程提取。部署、验收等特殊属性继续遵守账本 REQUIRED 证据要求，外部事实仍使用经过核实的 SourceSpec。保存成功不会自动赋予所有提取事实已核验状态。当前每轮支持一项明确修订，多项更正需要宿主继续审查。

读取结果在父进程等待输出锁后再次核对当前许可、目录与账本身份及本地修订。发送前更正、撤权或替换来源绑定都会拒绝旧结果。被拒绝的响应仅丢弃其所属的读取配对，下一问可以重新查询，迟到的旧响应不能清除新配对。原件保存回执同样在实际写入通道前复核本轮许可。

生命周期在实际 user/message 事件同步登记本地审核等待项，读取前等待已经消费的原件完成本地 qualify，期间新增消费也纳入等待。该等待与远程 observe 分开，原件的准备、禁记及本地修订不会排在远程保存之后。排队输入不会产生事实，失败审核会阻止读取旧快照。取消和关闭会撤销未完成等待，已提交修订保留原事件供重新授权后核对，不报告回滚。

应审查的 owner 输入准备失败后仍可能被 SDK 消费。生命周期保留其审查失败状态，阻止后续读取旧记忆。明确禁记且限制已经持久化的普通问句仍可使用独立读取许可。

旧 recall 在下游步骤及摘要前从活动会话中停用。SDK 的 pre-step 位于 step/start 之前，因此适配器使用合法的插件 user/message 替换旧节点，来源为 retired-recall，正文固定为“此前召回上下文已停用。”。原审计事件仍保留，活动上下文与下游摘要均看不到旧 recall 正文。每条停用召回会保留一条固定提示并占少量令牌，不代表已删除原件。

`pg_dsh_read` 用实际 SDK、非测试装配入口及临时 Hindsight 引擎验证原件保存、本地更正、下一问读取和 SDK 同会话重启，实际语言服务输入依次读取 6、7、7。它先暂停第一笔远程提取，捕获四次语言服务输入并核对本地修订后才释放，再核对两份文档、两次提取和五对 context/revision。两阶段均重新打开完整公开日志。该用例的 Python worker 未重启，语言、向量和含义审核均为合成实现。

这条路径仍是显式启动的隔离接入。自然语言含义审核由可信宿主提供，测试中的合成审核及语言回复不能证明任意纠错都能自动理解，也不能证明正式 DSH 桌面、Codex 已部署或真实模型回答正确。页面仍需单独维护与同版回读，不能把本地更正保存称为页面全部更新。

## 同控制器的多会话原件隔离

`bindDshControllerIntake` 按实际 controller 原始对象和固定 session ID 保存独立绑定。每个会话须由可信宿主分别确认项目、目录指纹、主用户归属与当前许可，同一 session 重复绑定仍拒绝。两个会话可以使用相同 requestId，准入、等待中的调用、持久接受状态及消息取消互相独立。

持久屏障前后核对同一 session 对象、agent.id、header.id 和目录身份。原对象的 header.id 被原位改写也会拒绝。`consumptionSignal(admission)` 仅为本绑定已登记的主用户原件返回取消信号，读取前重新检查 session、scope、owner、primary_session 与当前记录许可。它不为其他会话或未登记输入创建授权。

SDK 的 `agent/disposed` 使用 `{agent}` 事件参数，控制器、原件登记器和生命周期均按实际 agent 原始对象解除对应绑定，并兼容直接传入 agent 的宿主。同 ID 的其他对象不能关闭该绑定。卸载一份绑定或关闭一名 agent 不删除其他会话，controller 整体卸载则释放它的全部绑定与监听，并通过同步 `onDisposed` 通知生命周期撤销在途操作。卸载后读取和恢复均拒绝，不再产生新请求。已经提交的原件仍需独立核对，取消与卸载不能冒充回滚。

`tests_guard.pg_dsh_multi` 以真实 SDK 的单一上下文和公开控制器启动两份主会话，分别绑定两个临时项目和库。实际 queue 接收同名请求，准备和消费后经完整公开日志回读，再进入真实 `DshHostStorage` 与临时 Hindsight 引擎。用例另外检查取消、当前许可撤回、agent 关闭、重新登记主会话及 controller 卸载。测试中的语义流、owner 身份、许可控制及辅助服务为合成实现，父进程使用受控许可查询，数据库结果由独立只读连接核对。

这项用例覆盖同控制器多份原件生命周期。`DshHostRuntime` 与 `createDshSdkHost` 的显式启动入口选择一份主会话和读取器。下述 Loader 接入使用已有 SDK 上下文，按实际会话分别登记读取通道。任务选择、持续任务进度、实际执行边界、跨会话任务恢复准确率及正式桌面部署仍需各自验收。

## 已有 Cordis 宿主中的 Loader 插件

`dsh_plugin.mjs` 导出 Cordis 的 `name`、`inject`、`apply` 及默认插件对象。它使用现有 `agents`、`sessionController`、`sessions` 和 `sessionPersistence`，通过启动方提供的 `memoryGuardHost` 登记已有主会话与后续实际创建的主会话。插件自身不创建 Context、模型服务、登录身份或主会话。隔离 profile 可直接使用该模块的绝对路径，由实际 Loader 与 Include 加载。正式 profile 的安装和回滚仍须单独处理。

启动方调用 `createDshProjectHost` 提供固定的项目清单、bank、目录身份及工作进程选项，并显式提供 `isPrimary`、`isCurrent`、`isAuthorized`、`isReadAuthorized`、`reviewOriginal` 等同步策略。`isCurrent(binding)` 应查询实际注册表与控制器归属。读取和记录的许可分别判断。非 owner 输入沿用 SDK 提问规则，无法借事件中缺少 principal 获得原件登记许可。读取许可由可信宿主在每次实际执行时核对，不能仅从会话名字推断。

每个固定项目拥有一个由 Node 启动的 Python 工作进程。`project_worker.mjs` 使用显式 Python、工作进程文件、启动文件、环境与目录，启动文件的 `create_worker(runtime)` 返回 `WorkerBindings`。启动工厂负责实际 `DshHostStorage`、引擎、语义审核和关闭资源。它不寻找凭据，不加载默认远程模型，也不启动另一套 SDK。`tests_guard/dsh_loader_engine.py` 仅为合成测试工厂。

同项目会话共享账本、修订与工作进程，各自拥有读取通道。`host.bindDshSession` 按真实 SDK agent 原始对象登记回调，每对 context/revision 使用同一个不透明配对对象。`DshReadChannels` 为每对读取创建独立的实际 `DshHostReads`。取消、超时、异常或关闭只清理所属配对，旧响应与旧关闭句柄不能影响新配对或兄弟会话。插件释放自己拥有的句柄，进程最终结束时才使用全局 `host.close()`。

卸载时先关闭读取句柄、撤销生命周期并关闭会话 capability，再尝试清理活动上下文中的旧 recall。会话忙碌时，在原始控制器的创建上下文登记短期 pre-step 监听，后续步骤先清理并持久确认再继续。失败时该步骤拒绝进入，监听保留供重试，成功、agent 销毁或控制器卸载后移除。Cordis 服务代理的 `ctx` 会反映调用方，清理监听必须属于 `original(controller).ctx`。已经交给模型的输入与已开始发送的文字无法由这个监听撤回。

冷会话由 SDK 正常 resolve/resume 一次。staged controller 保留真实 owner 调用的上下文，在得到实际 agent 后调用可信登记器，再处理同一首问。原件准备、持久接受和实际消费继续各自核对。重复 requestId 沿用同一请求的处理结果，不能生成第二份原件准备。取消或当前身份发生变化时，旧调用无法取得新许可。

私有 stdio 使用实例标识、顺序号和请求配对。Python 的独立输入读取线程持续接收取消与失效，业务请求不会挡住控制消息。同步检查反映已经送达的父状态，Node 在发送与接受结果前再次核对真实当前策略。跨进程传递存在延迟，已发往远端的请求可能提交。取消、卸载或父子进程退出均不能证明远端已回滚，未知状态保留并按原编号只读核对。

工作进程异常后当前宿主保持不可用。启动方应关闭该宿主、重新核验当前策略后创建新实例，组件不会自动重发未知写入。Windows 虚拟环境可能经过 Python launcher，正常关闭会等待所拥有进程的退出，强制终止路径尚不能证明所有后代都已结束。进程内保留已退休的通道与配对标识用于拒绝迟到消息，长时间运行需要监测其数量并由启动方安排受控重启。

`pg_dsh_loader` 在新建合成 profile 中用真实 Loader、Include、SDK、公开会话日志、Node 拥有的 Python 工作进程和临时 Hindsight 引擎验证这一链路。模型响应、向量、登录身份、许可与含义审核由测试明确提供。独立只读 SQL 核对允许的原件与派生事实关联。该测试可证明隔离集成，无法证明正式 Desktop 已部署、任意自然语言审核正确、真实模型最终答对或正式时延成本达标。

## Codex 原件与本地更正接入

`stageCodexOriginalCopy` 在既有逐字节固定的 coding-agents 副本中接入三个官方 Node 入口。SessionStart、UserPromptSubmit 和 Stop 通过 `createCodexHookSupervisor` 创建的本机私有管道连接可信启动宿主。每次实际 CLI 调用由宿主预先登记实际 prompt、独立调用标识、当前主用户策略及可选 resume session。组件不会安装旧自制 Python hook，不恢复上游无约束 retain，也不会从历史文字取得权限。相同账户的恶意进程仍属于宿主信任边界。

`createCodexOriginalHost` 为每次启动方提交建立进程内不透明 token。准备记录绑定原生 session、turn 和完整 prompt 摘要，消费前不假设实际消息编号。`CodexHostStorage` 使用已有 DPAPI 原件 outbox，单独保护准备与原生消费绑定。原文先按本轮隐私审查处理，明确禁记采用 `excluded` 收据。收紧限制可在记录许可撤回后持久化，仍需当前主会话与固定项目的宿主核验。读取、记录和原件消费是分别核对的状态。

可信启动方为 `CodexTranscriptReader` 固定 rollout 根、项目目录和实际会话路径。读取器核对文件、目录身份、完整 JSONL、重复 JSON 成员、连续 ordinal 和已经读过的前缀。路径登记是本机宿主 API，不能暴露给模型工具。`fold_codex_original` 核对完整日志中的 session_meta、task_started、turn_context、retained_source、UserMessage 和 task_complete，并关联实际用户消息编号、保留消息编号及来源版本。当前支持已审阅的纯文本 exec/user 日志词汇，未知来源和不完整回合返回 review。

用户更正经当前许可、原话和含义审查后在本地账本生效，保留特殊属性的 REQUIRED 证据规则。远程原件保存独立进行。下一问需等此前已准备输入完成本地资格审查，已消费却未审查的输入取消后保持读取阻塞。取消不能证明其未消费。已完成保存或明确禁记的回合可正常结束。Stop 可能早于 task_complete 的持久化，宿主应在实际 CLI 结束后独立 recover，不能凭 Stop 标志确认消费。

Responses 边界核对本轮已确认 hook、原生 thread/session/turn 头和完整实际 prompt，只接受显式完整输入，拒绝 item_reference、compaction 及重复元数据成员。可信宿主在 `beforeRead` 后用同一个 VerifiedHostReader 读取 context/revision，将当前证据仅加入这一次下游请求。输入完整性检查无法为任意调用者建立 owner 身份，启动方策略仍需真实可靠。需要处理已有旧 Guard 注入的历史时继续使用 `CodexThread` 的独立归属回执核验。

`pg_codex_original` 使用固定实际 CLI、官方 staged Node hooks、私有管道、严格原生日志读取、真实本地账本与临时 Hindsight 引擎。正例连续三个回合输入6、更正7和提问，第三问实际模型输入证据为7，独立只读 SQL 核对两份允许原件和两条关联事实。另一例在真实日志证明更正已消费后调用宿主取消，后续读取拒绝，数据库没有原件或提取。该取消例不代表 CLI 原生中止，也不能撤回已经交给模型的旧输入。模型、向量及语义审核仍使用脚本依赖，测试无法证明模型最终回答准确率。

启用 recoverySession 与 approveRecovery 的新宿主默认先阻止读取。启动方调用 recoverPending，从持久准备索引发现无正文标识，以当前注册表重新确定实际会话路径与恢复许可，独立重开完整日志并执行相同消费核验。准备索引重新打开不恢复许可，旧进程 token 无法跨进程复用。未获准的有效原件和缺失原文都令发现返回 blocked，不能被省略成空队列后放行旧结论。明确隐私禁用的来源可以排除。

pg_codex_restart 在同一 Python 引擎进程中重新打开实际存储，分别启动五份独立 Node 宿主，覆盖准备、总权限拒绝、可读但原件恢复未获准、获准恢复及重复核对。实际 CLI resume 的下一次输入采用7，数据库只有一份原件、一条事实及一次提取。另测引擎提交后回执丢失，新宿主只读核对为 duplicate，没有重复提取。Python 和数据库进程未在该用例中重启，不能据此声称整个服务崩溃恢复已完成。

pg_codex_app_restart 将上述各阶段的 Python 应用宿主也依次关闭并重新启动。每项用例拥有五个新的 Python 工作进程和五个 Node 宿主，每个工作进程独立初始化和关闭真实 MemoryEngine，重新打开受保护准备索引、outbox 与账本。父测试仅持有独立只读 SQL 连接，并用 Windows 实际进程句柄核对旧工作进程已经退出。正常恢复及引擎提交后丢失回执两项均核对一次提取、一个原件及一条事实。数据库持续运行。独立 pg_codex_app_abrupt 组向同一模块传入 --abrupt-prepare，在持久准备完成、原件提取尚未开始时终止实际 Python 工作进程，核对退出码93、没有正常关闭消息和最终回执，再运行后续四个新宿主。此项只覆盖这个固定终止点，任意位置强杀、断电和数据库重启仍需另验。

pg_codex_server_restart 另在临时 PostgreSQL 集群上验证数据库服务重启。五阶段应用正常退出后，分别在持久准备完成及恢复提交后执行 pg_ctl 的 fast restart。每次核实临时 data_directory、旧 postmaster 句柄退出、新 PID 与启动时间、原只读连接失效和新只读连接归属。本地 SQLite 记忆文件摘要保持一致，丢失回执场景重启后继续按原件核对为 duplicate。此项覆盖独立新应用连接到正常重启后的数据库，在线引擎自动重连、提交中的数据库强杀和断电仍未验证。

旧 Codex 独立读取与 reference 路径现按原生 agent_id、agent_type 排除子代理，并在异步读取返回后复查来源。MCP 工具也在前后检查显式执行元数据。真实子代理测试使用实际 CLI 的 spawn_agent 与 wait_agent，脚本 Responses 与合成读取标记用于检验是否注入，不运行生成模型。报告保留经过字段筛选的父子会话、回合、钩子与 spawn/wait 关联，逐次请求仅记录合成标记次数，避免依赖临时 HTTP 正文。新建默认子线程与下述显式 fork 请求边界分别验证，双会话同时并发及全服务异常退出仍需实链测试。正式客户端配置、安装和业务库未由隔离测试修改。

### 继承上下文的子线程

实际 CLI 探针确认，fork_context=true 能继承父线程已有记忆注入，即使子线程没有自行读取。可信宿主可在当前 CodexThread 上调用 fork，固定实际子线程钩子、父线程当前回合和当前准入策略。CodexFork.prepare 对完整、无服务端会话引用的实际子请求核对 session、thread、turn、root、parent 及 subagent 元数据，只停用本父线程拥有的 reference 和独立 legacy 回执匹配的注入。缺失、变化、重复或不完整清单均拒绝。此对象不持有记忆读取或原件写入句柄。原始日志保持不变，其他用户文字和工具历史逐项保留。

父线程的原生子任务完成通知使用独立 CodexTranscriptReader 打开的已登记日志建立回执。native_notification_receipts 核对当前回合、原生工具来源、client_authored=false 和完整消息摘要。发送边界仅在验证副本中排除这些已匹配通知，再对真实完整输入逐条核对，不能按正文前缀识别通知或权限。

pg_codex_fork 用两个实际主线程顺序运行四次 fork_context=true，核对父子钩子、spawn/wait、原件入库与来源移除。子线程不读取也不写入，所拥有的注入在转发前清除。父线程仍按当前原件回查，来源删除后两份主线程均不交付旧值7。该能力依赖可信宿主装配完整出站请求边界，单独安装钩子不会自动清理继承内容。它不删除用户原话、工具结果或第三方写入的任意记忆，也不证明模型最终回答正确。

codex_native_cancel 在新建隐藏 Windows 控制台中启动实际 CLI，官方钩子准备合成更正后，仅向该控制台发送 Ctrl+C。它核对实际用户回合、generic.turn_aborted 通知和 interrupted 事件的顺序，未调用宿主 cancel。完整用户原件已经消费时，严格日志折叠允许携带 turn_aborted、interrupted 和通知序号的消费回执。complete_ordinal 在该分支表示回合终止位置，不证明助手任务或工具执行成功。通知缺失、伪造、错序、错回合及未知中止原因继续返回 review。

当前撤权负例调用实际存储，准备成功后撤回原件许可。中止原件虽可确认消费，qualify 仍被拒绝，beforeRead 继续阻断，旧账本值不会交付，引擎与模型调用为零。pg_codex_interrupted 正例在实际 Ctrl+C 后依次启动四个新 Python 应用与四个 Node 宿主，分别核对总权限拒绝、恢复准入未获准、重新获准恢复及重复核对。实际 CLI 续问得到更正证据7，独立 SQL 核对一个原件、一条事实和一次提取。它复用已有恢复接口，仍由可信宿主提供当前许可及含义审核。正式中止交互、任意工具副作用恢复和真实模型最终回答尚需验收。

## 固定任务的 SDK 工具注册

registerTaskExecutionTools 将两个空参数工具注册到已有 ctx.tools。启动方固定实际主会话 agent、项目目录身份、当前授权和 request 回调，回调连接已经拥有的 TaskExecutionHost。工具输入不能选择任务、命令或作用域。组件先占用本次执行位置，再调用同步策略，避免回调重入启动第二条操作。执行前、回执后和格式化后均复查同一会话、header、turn、step、signal 与权限。Python 最终动作入口继续核验 TaskStore 的原授权、环境和租约。

TaskSelectionHost 将已有任务选择、提案和确认机制接到同一会话。多任务时先返回候选，明确选择后由可信宿主显示 task、action、version 与 revision 对应的提案。TaskUserInput 的 session、turn、source 和 reply_to 必须来自宿主核对过的当前输入，不能由正文或模型工具参数自证。新问题会使待确认提案过期，旧会话的批准不会自动成为本会话的执行许可。自然语言选择复用现有语法，任意表达的理解能力仍需单独验证。

启动与继续使用同一产品工具注册器。TaskSelectionHost 在每次执行前把当前会话和 SDK 复查传给 TaskExecutionHost，最终 submit、观察结果、reconcile 和检查点写入分别复查。环境或观察回调关闭会话后停止更新与交付。继续只能查找宿主登记的原操作句柄或持久结果，丢失句柄与未知回执不会触发重新启动。关闭选择器仅关闭本会话的选择和提案，运行进程继续由原宿主拥有。

task_selection_sdk 通过实际 SDK 的六次用户消息和十次下游输入串联多任务选择、提案、对应确认、执行与继续。临时计算子进程仅启动一次，运行中和回执丢失时只观察，退出后独立结果更新检查点，另一任务保持未执行。当前用户来源及 reply_to 对应由合成宿主提供，模型工具选择为固定脚本。该证据无法证明正式客户端已收集真实授权，也无法证明通用自然语言理解准确率。

### 当前主会话的任务卡片确认

`task_card_actions.mjs` 提供显式服务子类与卡片注册器。启动方使用现有 SDK 的 ActionCards、Gateway 和 RemoteAccess，在原 Gateway 调用期间将 invocation 传到受控处理器。主会话原对象、header、cwd、owner principal、peer、请求、取消信号、卡片投影及当前项目许可在批准前后重新核对。卡片固定 task、action、version 和 revision，未知卡片、错误会话、非 owner 或重复确认均拒绝。一个 action kind 绑定一个固定会话，多会话应由启动方分别装配注册范围。导入模块不会修改正式 SDK 或创建身份与授权。

Python 的 TaskCardSelectionHost.approve_card 使用独立卡片调用事件编号，复用现有提案与确认事务。可信宿主将明确的 owner 卡片确认映射到现有 live_user 策略，卡片调用不作为 SDK user/message。确认本身不启动操作，后续空参数任务工具仍到 TaskExecutionHost 的最终执行检查。宿主还应提供真实路径身份和许可查询，固定会话编号与 owner 字段不能单独授予项目权限。确认已经提交后关闭可能保留已存审批，但当前宿主未获得可执行内存确认，新组合也不能凭旧审批自动启动。

`owner_task_card_sdk` 用实际安装版 Gateway、RemoteAccess、SessionController、ActionCards、公开消息与任务工具验证隔离流程。卡片编号对应真实 assistant/message，两次工具调用仅启动一个临时计算子进程，另一任务保持未执行。模型、peer身份及Python跨进程recheck为合成夹具，不能证明真实人类同意、登录认证、跨进程即时撤权或正式桌面加载。单元测试另覆盖回调关闭、属性读取重入、peer与header替换和取消。

### 既有项目工作进程的任务操作

可信启动工厂可在 WorkerBindings 中显式提供 TaskWorkerBindings，固定实际 TaskSelectionHost 或 TaskCardSelectionHost。默认 tasks=None 时拒绝任务操作。原有私有 project_worker 通道增加 task 操作，其载荷精确包含 operation 和 input，支持 receive、propose、approve、start 与 continue。执行与继续的 input 必须为空，传输载荷不能选择命令、操作编号或另一项目。当前用户和卡片来源仍须由实际父宿主核实，任意模型或历史文本不能直接构造可信输入。

dispatch_task_call 使用同一请求的 ContextVar，在自有线程运行同步任务接口，使工作进程事件循环继续接收取消、失效和权限回复。task_request_current 将同步检查接到现有父进程 permission-request，回复必须为 True，并在提交前后重新核对已经送达的控制状态。拒绝、超时、取消在本次调用内持续生效，调用结束后留下的回调失效。多次取消等待同一个实际同步回调结束，不声称线程已经被强制终止。任务请求串行处理，最终交付再次核对原任务绑定、存储对象、作用域及会话。

TaskWorkerBindings 固定任务存储原对象、路径、client/project、session 和启动回调身份，等待任务锁后及交付时均重新核对。父进程仍应对每个入站调用检查现行项目身份与授权。最后一次父许可回复与实际提交之间存在进程调度窗口，本机制不建立跨进程原子撤权。同步调用必须协作使用 recheck，长时间不响应取消的回调仍需由宿主监督。

关闭注册或实际 agent 销毁时移除工具并取消其信号。忽略取消的宿主请求仍计入 pending，whenIdle 等待实际回调结束，不声称取消已经回滚。task_execution_sdk 已改为使用此产品注册器，成功和失败两例继续通过真实 SDK 工具、真实子进程结果及更新后的检查点验证。

## 项目身份与迁移

- mapPathToBank 采用显式绝对路径和稳定库标识，目录显示名不参与路由。可以分别放在 harnesses.codex 与 harnesses.dsh 下。同名目录使用独立标识，内层明确映射优先。矛盾别名、空的内层映射、未登记的嵌套 Git 仓库及未知标识都会拒绝读取。普通子目录沿用父目录映射，需要隔离的子项目应显式登记或设为空字符串禁用。
- 分支由宿主配置显式提供。例如在 banks.demo 中设置 memoryGuardBranch 为 main。也可在客户端或路径配置中设置，库配置优先。默认空字符串，仅读取未绑定分支的记录。绑定分支时，读取前与交付前各核对一次 git symbolic-ref HEAD。配置与实际分支不符、分离 HEAD、无 Git 仓库或无法检查时均拒绝读取。用户文本、工具参数与旧缓存都不能选择分支。
- 每个客户端的每个项目都必须在 memoryGuardIdentities 中登记固定指纹。指纹绑定客户端、项目标识、卷与目录文件身份，Git 仓库还绑定 .git 目录或文件身份。重建仓库后需重新核实并登记。读取入口不会自动登记或更新指纹。请把配置存放在项目外由可信宿主管理的目录中。
- 同卷移动保留目录文件身份时，核实归属并更新路径映射，保留原库标识和指纹。复制到新卷或重建目录后，先独立核实归属，再用 identity.mjs 重新计算指纹。旧址的新项目分配新库并单独登记指纹。无需为显示名变更重建库。

同库多工作树需明确列出所有工作树和各自分支，并用 git rev-parse 核对各工作树的 Git 公共目录一致。以下为两个目录均已核实归属后的客户端配置片段。两处指纹分别由 identity.mjs codex demo 加上对应绝对目录生成。缺少目录、分支重复或与其他分支配置冲突时，读取会被拒绝。

~~~json
{
  "harnesses": {
    "codex": {
      "mapPathToBank": {"C:/work/main": "demo", "C:/work/release": "demo"},
      "memoryGuardIdentities": {"demo": {"主目录指纹": "main", "发布目录指纹": "release"}}
    }
  }
}
~~~
